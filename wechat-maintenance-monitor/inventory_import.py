"""Merge explicit Android inventory observations into the local workbench in one transaction."""
from collections import defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
import unicodedata
from uuid import UUID, uuid4

from core import now
import inventory_review as review
import unit_map
from workbench import Conflict, Invalid, require, text, validate


# The equipment type and air options govern display; stable point IDs govern stored ownership.
POINTS = {p['id']: (None, p) for p in [*unit_map.SHARED.values(), *unit_map.DAMPERS.values()]}
for _owner in ('water', 'dx'):
    POINTS.update({p['id']: (_owner, p) for p in unit_map.CATALOG[_owner]})
EXTRA_ID = re.compile(r'extra-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')

MISSING = object()
ASSET_FIELDS = ('name', 'code', 'location', 'status')
CONFIG_FIELDS = ('type', 'air.label', 'air.connection', 'cabinet.controller', 'cabinet.layout')
OBSERVATION_FIELDS = ('name', 'status', 'note')
FIELD_LABELS = {'name': '名称', 'code': '编号', 'location': '位置', 'type': '冷却方式',
                'air.label': '现场风路名称', 'air.connection': '进风接管', 'cabinet.controller': '控制器',
                'cabinet.layout': '机柜布局', 'valve.zone': '调节阀安装位置', 'status': '状态', 'note': '备注',
                'kind': '点位类别', 'zone': '安装位置'}


@dataclass
class Snapshot:
    phone_id: str
    revision: int
    fields: dict
    point_owners: dict
    fingerprint: str


def _choice(value, choices, label):
    require(value in choices, label + '无效')
    return value


def _prepare(row):
    require(isinstance(row, dict), '手机设备必须是对象')
    raw_id = text(row.get('id'), '手机设备 UUID', True, 64)
    try:
        phone_id = str(UUID(raw_id))
    except ValueError:
        raise Invalid('手机设备 UUID 无效') from None
    revision = row.get('revision')
    require(type(revision) is int and 0 < revision <= 2**63 - 1, '手机设备版本须为正整数')
    air = unit_map._air_fields(row.get('air'))
    cabinet = row.get('cabinet')
    require(isinstance(cabinet, dict) and 'type' in row, '缺少设备配置')
    fields = {key: text(row.get(key), FIELD_LABELS[key], key == 'name') for key in ('name', 'code', 'location')}
    if 'status' in row:
        fields['status'] = _choice(row['status'], ('在用', '停用', '维修中'), '设备状态')
    fields.update({'type': _choice(row['type'], (None, 'water', 'dx'), '冷却方式'),
                   'air.label': air['label'], 'air.connection': air['connection'],
                   'cabinet.controller': _choice(cabinet.get('controller'), ('unknown', 'ddc', 'plc'), '控制器'),
                   'cabinet.layout': _choice(cabinet.get('layout'), ('unknown', 'separate', 'combined'), '机柜布局')})
    require(isinstance(row.get('points'), list), '请提供手机已记录的点位数组')
    point_owners = {}
    for point in row['points']:
        require(isinstance(point, dict), '手机点位格式无效')
        pid = text(point.get('id'), '点位编号', True, 80)
        require(pid not in point_owners, '重复的手机点位编号：' + pid)
        if pid in POINTS:
            owner, template = POINTS[pid]
            require(point.get('kind') == template['kind'], '点位类别不符：' + pid)
            if pid in unit_map.VALVE_PART_IDS:
                zone = _choice(point.get('zone'), unit_map.PIPE_ZONES['water'], '调节阀安装位置')
                require(fields.get('valve.zone', zone) == zone, '同一调节阀的阀体和执行器位置不一致')
                fields['valve.zone'] = zone
            else:
                require(point.get('zone') == template['zone'], '点位区域不符：' + pid)
        else:
            require(pid == point['id'] and EXTRA_ID.fullmatch(pid), '未知的手机点位编号：' + pid)
            owner = _choice(point.get('owner'), ('water', 'dx'), '新增点位所属机型')
            fields[pid + '.owner'] = owner
            fields[pid + '.zone'] = _choice(point.get('zone'), ('air-in', 'air-out', 'body') + unit_map.PIPE_ZONES[owner], '点位区域')
            fields[pid + '.kind'] = _choice(point.get('kind'), unit_map.KINDS, '点位类别')
        fields[pid + '.name'] = text(point.get('name'), '点位名称', True, 80)
        fields[pid + '.note'] = text(point.get('note'), '点位备注', maximum=1000)
        fields[pid + '.status'] = _choice(point.get('status'), unit_map.STATUSES, '点位状态')
        point_owners[pid] = owner
    canonical = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return Snapshot(phone_id, revision, fields, point_owners, sha256(canonical.encode()).hexdigest())


def _desktop(store, key, asset):
    view = unit_map._view(store, key)
    fields = {k: asset.get(k, '') for k in ASSET_FIELDS}
    fields.update({'type': view['type'], 'air.label': view['air']['label'], 'air.connection': view['air']['connection'],
                   'cabinet.controller': view['cabinet']['controller'], 'cabinet.layout': view['cabinet']['layout']})
    saved = {}
    for pid, owner, name, status, note, zone, kind in store.db.execute("""
        SELECT point_id, unit_type, name, status, note, zone, kind FROM unit_map_points WHERE device_id=?
    """, (key,)):
        saved[pid] = (owner, name, status, note, zone, kind)
        if pid not in POINTS and pid != unit_map.OLD_VALVE_ID and owner in ('water', 'dx'):
            fields.update({pid + '.owner': owner, pid + '.zone': zone, pid + '.kind': kind})
        elif pid not in POINTS or owner != POINTS[pid][0]:
            continue
        fields.update({pid + '.name': name, pid + '.status': status, pid + '.note': note})
    if any(pid in saved and saved[pid][0] == 'water' for pid in (*unit_map.VALVE_PART_IDS, unit_map.OLD_VALVE_ID)):
        fields['valve.zone'] = unit_map._valve_zone(store, key)
    return fields, saved


def _field_label(key, fields):
    if key == 'status':
        return '设备状态'
    if key in FIELD_LABELS:
        return FIELD_LABELS[key]
    pid, attr = key.split('.')
    name = POINTS[pid][1]['name'] if pid in POINTS else fields[pid + '.name']
    return name + ' / ' + FIELD_LABELS[attr]


def _empty(key, value):
    return (value is MISSING or value is None or value == '' or
            (key in ('air.connection', 'cabinet.controller', 'cabinet.layout') and value == 'unknown') or
            (key.endswith('.status') and value == 'uninspected'))


def _baseline(raw):
    data = json.loads(raw) if raw else {}
    if data.get('schema') == 2:
        return data['phone'], data['desktop'], False
    return data, {}, bool(data)


def _merge_value(phone, local, old_phone, old_desktop, legacy, key):
    if local == phone:
        return local, False
    if legacy and old_phone is not MISSING:
        return local, True
    if phone == old_phone:
        return local, False
    if old_phone is MISSING:
        if key.endswith(('.status','.note')) and local is not MISSING:
            # _desktop exposes these attributes only for explicitly saved points.
            # A blank note or a reset to uninspected can itself be the latest desktop edit.
            return local, True
        if _empty(key, local):
            return phone, False
        return local, not _empty(key, phone)
    if old_desktop is not MISSING and local == old_desktop:
        return phone, False
    return local, True


def _merge_fields(store, device, snapshot, previous, desktop_history, legacy, desktop, only=None):
    merged = dict(desktop)
    pending = {scope[6:] for scope, in store.db.execute(
        "SELECT scope FROM inventory_reviews WHERE phone_id=? AND scope LIKE 'field:%'", (snapshot.phone_id,))}
    for key in only if only is not None else snapshot.fields:
        phone = snapshot.fields[key]
        if device.startswith('ecm:') and key in ('name','code','location'):
            continue  # The external directory owns these attributes.
        local = desktop.get(key, MISSING)
        value, conflict = _merge_value(phone, local, previous.get(key,MISSING),
                                       desktop_history.get(key,MISSING),legacy,key)
        if conflict or key in pending:
            _field_review(store,device,snapshot,key)
        elif value is not MISSING:
            merged[key] = value
    return merged


def _field_review(store,device,snapshot,key):
    review.queue(store.db,snapshot.phone_id,'field:'+key,'field',
                 {'device':device,'name':snapshot.fields['name'],'key':key,'label':_field_label(key,snapshot.fields),
                  'phone':snapshot.fields[key]})


def _apply_config(store, key, before, merged):
    if before['type'] != merged['type']:
        if merged['type'] is None:
            store.db.execute('DELETE FROM unit_map_types WHERE device_id=?', (key,))
        else:
            store.db.execute("""INSERT INTO unit_map_types(device_id,unit_type) VALUES(?,?)
                ON CONFLICT(device_id) DO UPDATE SET unit_type=excluded.unit_type""", (key, merged['type']))
    if any(before[k] != merged[k] for k in ('air.label', 'air.connection')):
        unit_map._save_air(store, key, {'label': merged['air.label'], 'connection': merged['air.connection']})
    if any(before[k] != merged[k] for k in ('cabinet.controller', 'cabinet.layout')):
        store.db.execute("""INSERT INTO unit_map_cabinets(device_id,controller,layout) VALUES(?,?,?)
            ON CONFLICT(device_id) DO UPDATE SET controller=excluded.controller,layout=excluded.layout""",
                         (key, merged['cabinet.controller'], merged['cabinet.layout']))


def _apply_points(store, key, snapshot, merged, saved, conflicts):
    changed = False
    valve_touched = False
    for pid, owner in snapshot.point_owners.items():
        existing = saved.get(pid)
        if existing and existing[0] != owner:
            conflicts.append(f"{snapshot.fields['name']} · {snapshot.fields[pid + '.name']}：旧记录归属不同，已保留")
            continue
        if pid in POINTS:
            template = POINTS[pid][1]
            zone = merged.get('valve.zone', 'water-return') if pid in unit_map.VALVE_PART_IDS else template['zone']
            kind = template['kind']
        else:
            zone = merged.get(pid + '.zone', MISSING)
            kind = merged.get(pid + '.kind', MISSING)
        fields = [merged.get(pid + '.' + f, MISSING) for f in OBSERVATION_FIELDS]
        if MISSING in (*fields, zone, kind):
            continue  # A field removed locally is not restored by an unchanged phone field.
        values = (owner, *fields, zone, kind)
        if existing != values:
            store.db.execute("""
                INSERT INTO unit_map_points(device_id,point_id,unit_type,name,status,note,zone,kind)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(device_id,point_id) DO UPDATE SET
                  name=excluded.name,status=excluded.status,note=excluded.note,zone=excluded.zone,kind=excluded.kind
            """, (key, pid, *values))
            changed = True
        if pid in unit_map.VALVE_PART_IDS:
            valve_touched = True
    if valve_touched:
        zone = merged['valve.zone']
        count = store.db.execute("""UPDATE unit_map_points SET zone=? WHERE device_id=? AND unit_type='water'
            AND point_id IN (?,?) AND zone<>?""", (zone, key, *unit_map.VALVE_PART_IDS, zone)).rowcount
        changed = changed or count > 0
    return changed


def _key(identifier):
    return identifier if identifier.startswith('ecm:') else 'local:' + identifier


def _state_assets(state):
    return {'local:' + row['id']:row for row in state['devices']}


def _mapping(store,phone):
    return store.db.execute('SELECT device_id,revision,fingerprint,baseline FROM inventory_mobile_devices WHERE phone_id=?',
                            (phone,)).fetchone()


def _external(store, supplied=None):
    rows = unit_map._saved_ecm_devices(store)
    for row in supplied or ():
        if row.get('source') == 'ecm' or row.get('id','').startswith('ecm:'):
            rows[row['id']] = {k:row.get(k) for k in ('id','name','code','location','ecmMode')}
    statuses = dict(store.db.execute('SELECT device_id,status FROM inventory_ecm_status'))
    return {key:dict(item, status=statuses.get(key,'')) for key,item in rows.items()
            if str(item.get('ecmMode') or '').strip().casefold() != 'simulation'}


def _read_asset(store,key):
    if key.startswith('ecm:'):
        return _external(store).get(key)
    return _state_assets(store.state()['state']).get(key)


def _save_baseline(store,snapshot,key,previous,desktop_history,desktop):
    # A one-way import cannot tell the phone about a desktop-only edit.
    # Retain that comparison point until both values converge or an operator resolves it.
    next_desktop = dict(desktop_history)
    next_desktop.update((k,v) for k,v in snapshot.fields.items() if desktop.get(k,MISSING)==v)
    history = {'schema':2, 'phone':previous | snapshot.fields, 'desktop':next_desktop}
    identifier = key if key.startswith('ecm:') else key.removeprefix('local:')
    store.db.execute("""INSERT INTO inventory_mobile_devices(phone_id,device_id,revision,fingerprint,baseline)
        VALUES(?,?,?,?,?) ON CONFLICT(phone_id) DO UPDATE SET device_id=excluded.device_id,
        revision=excluded.revision,fingerprint=excluded.fingerprint,baseline=excluded.baseline""",
                     (snapshot.phone_id,identifier,snapshot.revision,snapshot.fingerprint,review.encode(history)))


def _set_asset_fields(store,key,asset,merged):
    changed = any(asset.get(k,'') != merged[k] for k in ASSET_FIELDS)
    if changed and key.startswith('ecm:'):
        store.db.execute("""INSERT INTO inventory_ecm_status VALUES(?,?) ON CONFLICT(device_id) DO UPDATE SET
                            status=excluded.status""", (key,merged['status']))
        asset['status'] = merged['status']
    elif changed:
        asset.update({k:merged[k] for k in ASSET_FIELDS},updatedAt=now())
    return changed


def _link_point(store,phone,pid,target):
    linked = store.db.execute('SELECT mobile_id,target_id FROM inventory_point_links '
                              'WHERE phone_id=? AND (mobile_id=? OR target_id=?)',(phone,pid,target)).fetchall()
    require(not linked or linked==[(pid,target)],'这台手机已经把该点位登记为另一只仪表，请核对')
    if not linked:
        store.db.execute('INSERT INTO inventory_point_links VALUES(?,?,?)',(phone,pid,target))


def _similar(saved,fields,pid,owner,links):
    def instrument_name(value):
        return ''.join(unicodedata.normalize('NFKC',value).casefold().split())
    signature = (instrument_name(fields[pid+'.name']),fields[pid+'.zone'],fields[pid+'.kind'])
    return [target for target, (group,name,_status,_note,zone,kind) in saved.items()
            if target != pid and target not in POINTS and target != unit_map.OLD_VALVE_ID and target not in links.values() and
            group == owner and (instrument_name(name),zone,kind) == signature]


def _match_points(store,key,snapshot,saved,previous):
    links = dict(store.db.execute('SELECT mobile_id,target_id FROM inventory_point_links WHERE phone_id=?',
                                  (snapshot.phone_id,)))
    fields = dict(snapshot.fields)
    owners = {}
    archived = dict(store.db.execute('SELECT source_id,target_id FROM inventory_point_archives WHERE device_id=?',(key,)))
    for pid,owner in snapshot.point_owners.items():
        if pid in POINTS:
            owners[pid] = owner
            continue
        target = links.get(pid,archived.get(pid,pid))
        require(previous.get(target+'.owner',owner) == owner and (target not in saved or saved[target][0] == owner),
                '已建立的自定义点位不能变更所属机型：'+fields[pid+'.name'])
        subset = {attr:fields.pop(pid+'.'+attr) for attr in ('name','kind','owner','zone','note','status')}
        historical = target==pid and pid in saved and pid+'.owner' in previous
        if pid not in links and target==pid and (pid not in saved or historical):
            candidates = _similar(saved,snapshot.fields,pid,owner,links)
            if historical:
                candidates = [c for c in candidates if c+'.owner' not in previous]
            if candidates or review.get_review(store.db,snapshot.phone_id,'point:'+pid):
                data = {'device':key,'pid':pid,'point':subset,'candidates':candidates,'name':fields['name'],
                        'historical':historical}
                review.queue(store.db,snapshot.phone_id,'point:'+pid,'point',data)
                continue
        require(target not in owners, '同一台设备的点位身份重复')
        _link_point(store,snapshot.phone_id,pid,target)
        links[pid] = target
        owners[target] = owner
        fields.update({target+'.'+k:v for k,v in subset.items()})
    return Snapshot(snapshot.phone_id,snapshot.revision,fields,owners,snapshot.fingerprint)


def _planned_codes(store,snapshots,assets):
    # Validate simultaneous moves against final occupancy, including chains and cycles.
    requested = defaultdict(set)
    for s in snapshots:
        row = _mapping(store,s.phone_id)
        if not row or not row[0] or s.revision <= row[1] or _key(row[0]) not in assets:
            continue
        key = _key(row[0])
        old_pc = assets[key]['code']
        phone,pc,legacy = _baseline(row[3])
        value,conflict = _merge_value(s.fields['code'],old_pc,phone.get('code',MISSING),
                                      pc.get('code',MISSING),legacy,'code')
        if value != old_pc and not conflict and not review.get_review(store.db,s.phone_id,'field:code'):
            requested[key].add(value)
    accepted = {k:next(iter(v)) for k,v in requested.items() if len(v)==1}
    while True:
        occupancy = defaultdict(list)
        for key,asset in assets.items():
            code = accepted.get(key,asset['code'])
            if code:
                occupancy[code].append(key)
        blocked = {key for group in occupancy.values() if len(group)>1 for key in group if key in accepted}
        if not blocked:
            return accepted
        for key in blocked:
            del accepted[key]


def _bind_device(store,state,assets,external,snapshot,explicit):
    code = snapshot.fields['code']
    matches = {key:asset for key,asset in assets.items() if code and asset['code']==code}
    outside = {key:asset for key,asset in external.items() if code and asset['code']==code}
    if explicit is None and (outside or len(matches)>1 or review.get_review(store.db,snapshot.phone_id,'device')):
        review.queue(store.db,snapshot.phone_id,'device','device',
                     {'name':snapshot.fields['name'],'outside':outside,'snapshot':asdict(snapshot)})
        return None,False
    if explicit and explicit.startswith('ecm:'):
        require(explicit in outside,'外部设备目录已变化，请重新核对')
        unit_map.cache_ecm_device(store,outside[explicit])
        return explicit,False
    if explicit and explicit.startswith('local:'):
        require(explicit in matches,'设备台账已变化，请重新核对')
        return explicit,False
    if not explicit and matches:
        return next(iter(matches)),False
    key = 'local:' + uuid4().hex
    record = {k:snapshot.fields[k] for k in ASSET_FIELDS if k in snapshot.fields}
    record.setdefault('status','在用')
    if matches:
        record['code'] = ''  # An explicitly distinct unit cannot share a local register number.
    asset = dict(validate('devices',record,state),id=key.removeprefix('local:'),createdAt=now())
    state['devices'].insert(0,asset)
    assets[key] = asset
    return key,True


def _import_one(store,state,assets,external,snapshot,report,planned,explicit=None):
    phone = snapshot.phone_id
    row = _mapping(store,phone)
    previous,pc_history,legacy = _baseline(row[3] if row else None)
    pending = review.get_review(store.db,phone,'device')
    last = (row[1],row[2]) if row else None
    if pending and not explicit:
        old = pending['snapshot']
        last = (old['revision'],old['fingerprint'])
    if row and (not row[0] or _key(row[0]) not in (external if row[0].startswith('ecm:') else assets)):
        review.notice(store.db,phone,'missing',snapshot.fields['name']+'：已关联设备已删除或目录暂不可用，未新建')
        report['unchanged'] += 1
        return False
    if row and row[0] and not row[0].startswith('ecm:'):
        if legacy:
            store.db.execute('INSERT OR IGNORE INTO inventory_legacy_bindings VALUES(?)',(phone,))
        historic = store.db.execute('SELECT 1 FROM inventory_legacy_bindings WHERE phone_id=?',(phone,)).fetchone()
        if historic:
            local = assets[_key(row[0])]
            matches = sorted(k for k,v in external.items() if local['code'] and v['code']==local['code'])
            if matches:
                msg = f"{local['name']} · 旧版已关联本地台账；ECM 有相同编号“{local['code']}”（{'、'.join(matches)}）。" \
                      "本地设备和工单继续保留，请核对历史归属"
                review.notice(store.db,phone,'historical-binding',msg,'确认保留原本地绑定')
    if last and (snapshot.revision < last[0] or (snapshot.revision == last[0] and
                 (not legacy or snapshot.fingerprint != last[1]))):
        if snapshot.revision < last[0]:
            report['stale'] += 1
        elif last[1] != snapshot.fingerprint:
            review.notice(store.db,phone,'revision:'+str(snapshot.revision)+':'+snapshot.fingerprint,
                          f"{snapshot.fields['name']}：相同手机版本 {snapshot.revision} 的内容不同，已保留电脑记录")
        report['unchanged'] += 1
        return False
    created = False
    if row:
        key = _key(row[0])
    else:
        key,created = _bind_device(store,state,assets,external,snapshot,explicit)
        if key is None:
            report['unchanged'] += 1
            return False
        if not created:
            report['linked'] += 1
    asset = (external if key.startswith('ecm:') else assets)[key]
    before,saved = _desktop(store,key,asset)
    snapshot = _match_points(store,key,snapshot,saved,previous)
    merged = _merge_fields(store,key,snapshot,previous,pc_history,legacy,before)
    if explicit=='different' and created and not before['code']:
        merged['code'] = before['code']
        pc_history['code'] = before['code']
    elif merged['code'] != before['code'] and not key.startswith('ecm:') and (
            (row and planned.get(key) != merged['code']) or
            (not row and any(a['code']==merged['code'] for k,a in assets.items() if k!=key))):
        _field_review(store,key,snapshot,'code')
        merged['code'] = before['code']
    ledger_changed = _set_asset_fields(store,key,asset,merged)
    _apply_config(store,key,before,merged)
    messages = []
    points_changed = _apply_points(store,key,snapshot,merged,saved,messages)
    for msg in messages:
        review.notice(store.db,phone,'ownership:'+review.digest(msg),msg)
    actual,_ = _desktop(store,key,asset)
    _save_baseline(store,snapshot,key,previous,pc_history,actual)
    changed = ledger_changed or points_changed or any(before[k]!=merged[k] for k in CONFIG_FIELDS)
    report['created' if created else 'updated' if changed else 'unchanged'] += 1
    return created or (ledger_changed and not key.startswith('ecm:'))


def _report():
    return dict(created=0,updated=0,unchanged=0,linked=0,stale=0,conflicts=[])


def ingest_inventory(store, payload, external_devices=None):
    require(isinstance(payload,dict) and payload.get('format') == 'cn.maintenance.inventory' and
            type(payload.get('version')) is int and payload['version']==1,'请选择版本 1 的手机机组盘点文件')
    require(isinstance(payload.get('devices'),list),'设备列表格式无效')
    snapshots = [_prepare(row) for row in payload['devices']]
    phones = {s.phone_id for s in snapshots}
    require(len(phones)==len(snapshots),'同一份盘点文件含重复的设备 UUID')
    report = _report()
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        state = store.state()['state']
        assets = _state_assets(state)
        external = _external(store,external_devices)
        planned = _planned_codes(store,snapshots,assets)
        changed = False
        for snapshot in sorted(snapshots,key=lambda s:not bool(_mapping(store,s.phone_id))):
            if _import_one(store,state,assets,external,snapshot,report,planned):
                changed = True
        if changed:
            store._save(state)
        report['conflicts'] = [item['message'] for item in _reviews(store, phones=phones)]
    return report


def _pretty(key,value):
    if value is None or value=='':
        return '未登记'
    if (key in CONFIG_FIELDS and key!='air.label') or key=='valve.zone' or key.endswith(('.zone','.kind','.status')):
        return {'fault':'故障','normal':'正常','uninspected':'未核查','unknown':'待核对','water':'水机组',
                'dx':'氟冷机组','water-supply':'冷冻水供水','water-return':'冷冻水回水','liquid-line':'液管',
                'gas-line':'气管','air-in':'进风侧','air-out':'出风侧','body':'箱体','pressure':'压力表',
                'temperature':'温度表','component':'设备部件','other':'其他','mixed':'新风和回风','outdoor':'新风',
                'return':'回风','separate':'分柜','combined':'合柜','ddc':'DDC','plc':'PLC'}.get(value,value)
    return value


def _asset_options(rows, source):
    labels = {k:' · '.join(filter(None,(source,a['name'],a.get('code'),a.get('location'))))
              for k,a in rows.items()}
    duplicate = defaultdict(int)
    for label in labels.values():
        duplicate[label] += 1
    return [review.option(k, label + (' · '+k.split(':',1)[-1] if duplicate[label]>1 else ''))
            for k,label in labels.items()]


def _details(store, row, live_external=None, assets=None, views=None):
    phone,scope,nonce,kind,raw = row
    data = json.loads(raw)
    opt = review.option
    version = None
    if kind=='notice':
        msg = data['message']
        options = [opt('ack',data.get('label','确认已阅读'))]
    elif kind=='device':
        snapshot = data['snapshot']
        code = snapshot['fields']['code']
        local = assets if assets is not None else _state_assets(store.state()['state'])
        inside = {k:v for k,v in local.items() if k.startswith('local:') and code and v['code']==code}
        outside = _device_candidates(store,data,live_external)
        msg = f"{data['name']} · 编号“{code}”需要确认设备身份，选择后再合并盘点记录"
        options = _asset_options(inside,'关联本地') + _asset_options(outside,'关联 ECM')
        options.append(opt('different','另建本地设备'+('（编号留空）' if inside else '')))
    else:
        key = data['device']
        asset = assets.get(key) if assets is not None else _read_asset(store,key)
        if not asset:
            msg = data['name']+' · 原设备不可用，请核对设备目录'
            options = [opt('ack','确认已阅读')]
        else:
            if views is None:
                fields,saved = _desktop(store,key,asset)
            else:
                if key not in views:
                    views[key] = _desktop(store,key,asset)
                fields,saved = views[key]
            if kind=='field':
                label = data['label']
                current = fields.get(data['key'])
                version = (data['key'] in fields,current)
                msg = f"{data['name']} · {label}：电脑“{_pretty(data['key'],current)}”，手机“{_pretty(data['key'],data['phone'])}”"
                options = [opt('desktop','保留电脑记录'),opt('phone','采用手机记录')]
            else:
                p = data['point']
                links = dict(store.db.execute('SELECT mobile_id,target_id FROM inventory_point_links WHERE phone_id=?',(phone,)))
                pid = data['pid']
                candidates = _similar(saved,{pid+'.'+k:v for k,v in p.items()},pid,p['owner'],links)
                historical = data.get('historical') and pid in saved
                if historical:
                    candidates=[i for i in candidates if i in data['candidates']]
                locality = _pretty('point.zone',p['zone'])
                msg = f"{data['name']} · {locality} · {p['name']}：" + (
                    '已有历史登记疑似重复。确认同一只后，原登记将归入历史点位' if historical else
                    '请确认是否为同一只现场仪表，核对前不计入点数')
                options = []
                for i in candidates:
                    label = '同一只 · '+saved[i][1]+' · '+_pretty('point.status',saved[i][2])
                    if saved[i][3]:
                        label += ' · '+saved[i][3][:50]
                    options.append(opt('same:'+i,label+(' · '+i if len(candidates)>1 else '')))
                options.append(opt('different','保留独立登记' if historical else '独立的另一只仪表'))
                version = {i:saved[i] for i in candidates}
                if historical:
                    version[pid] = saved[pid]
    # Invalidate a rendered choice when either source or the selectable assets change.
    token = nonce+'.'+review.digest([version,msg,options])
    return {'id':token,'kind':kind,'message':msg,'options':options}


def _device_candidates(store,data,live_external=None):
    code = data['snapshot']['fields']['code']
    if live_external is not None:
        return {v['id']:v for v in live_external if v.get('id','').startswith('ecm:')
                and not v.get('cached') and code and v.get('code')==code
                and str(v.get('ecmMode') or '').strip().casefold()!='simulation'}
    cached = unit_map._saved_ecm_devices(store)
    candidates = dict(data['outside'])
    for k,v in cached.items():
        candidates[k] = dict(v,ecmMode=v.get('ecmMode') or candidates.get(k,{}).get('ecmMode'))
    return {k:v for k,v in candidates.items() if code and v['code']==code and
            str(v.get('ecmMode') or '').strip().casefold()!='simulation'}


def _reviews(store, phones=None, live_external=None):
    rows=store.db.execute('SELECT phone_id,scope,nonce,kind,data FROM inventory_reviews ORDER BY rowid')
    selected = [row for row in rows if phones is None or row[0] in phones]
    if not selected:
        return []
    assets = _state_assets(store.state()['state']) | _external(store)
    views = {}
    return [_details(store,row,live_external,assets,views) for row in selected]


def list_reviews(store,live_external=None):
    store.db.execute('SAVEPOINT review_list')
    try:
        return {'reviews':_reviews(store,live_external=live_external)}
    finally:
        store.db.execute('RELEASE review_list')


def _resolve_field(store,row,data,choice):
    phone = row[0]
    device = data['device']
    state = store.state()['state']
    assets = _state_assets(state)
    asset = _external(store).get(device) if device.startswith('ecm:') else assets.get(device)
    require(asset is not None,'设备目录已变化，请重新核对')
    fields,saved = _desktop(store,device,asset)
    key = data['key']
    value = data['phone']
    if choice=='phone':
        if key in ASSET_FIELDS:
            require(not (key=='code' and value and any(a['code']==value for k,a in assets.items() if k!=device)),
                    '这个编号仍被其他本地设备使用，请先调整编号')
            if _set_asset_fields(store,device,asset,fields | {key:value}) and not device.startswith('ecm:'):
                store._save(state)
        elif key in CONFIG_FIELDS:
            _apply_config(store,device,fields,fields | {key:value})
        elif key=='valve.zone':
            cursor=store.db.execute("""UPDATE unit_map_points SET zone=? WHERE device_id=? AND unit_type='water'
                                       AND point_id IN (?,?)""",(value,device,*unit_map.VALVE_PART_IDS))
            require(cursor.rowcount>0,'阀门记录已变化，请重新核对')
        else:
            pid,attribute = key.split('.')
            require(pid in saved and attribute in ('name','zone','kind','status','note'),'点位记录已变化，请重新核对')
            store.db.execute(f'UPDATE unit_map_points SET {attribute}=? WHERE device_id=? AND point_id=?',
                             (value,device,pid))
    new_fields,_ = _desktop(store,device,asset)
    mapped = _mapping(store,phone)
    mobile_base,pc_base,_ = _baseline(mapped[3])
    mobile_base[key] = value
    if key in new_fields:
        pc_base[key] = new_fields[key]
    else:
        pc_base.pop(key,None)
    store.db.execute('UPDATE inventory_mobile_devices SET baseline=? WHERE phone_id=?',
                     (review.encode({'schema':2,'phone':mobile_base,'desktop':pc_base}),phone))


def _archive_point(store,device,source,target,saved):
    # This branch runs only after the operator selects a specific physical instrument.
    owner,name,status,note,zone,kind = saved[source]
    original = dict(id=source,owner=owner,name=name,status=status,note=note,zone=zone,kind=kind)
    archive = 'inventory-archive-'+uuid4().hex
    mapped_id = device if device.startswith('ecm:') else device.removeprefix('local:')
    related = store.db.execute('SELECT phone_id,baseline FROM inventory_mobile_devices WHERE device_id=?',(mapped_id,)).fetchall()
    for phone,raw in related:
        existing = dict(store.db.execute('SELECT mobile_id,target_id FROM inventory_point_links WHERE phone_id=?',(phone,)))
        previous,_,_ = _baseline(raw)
        require(not ((source in existing.values() and target in existing.values()) or
                     (source+'.owner' in previous and target+'.owner' in previous)),
                '另一份手机盘点已将这两只仪表分别登记，请保留原登记并人工核对')
        for row in store.db.execute('SELECT scope FROM inventory_reviews WHERE phone_id=?',(phone,)):
            require(not row[0].startswith('field:'+source+'.'),'原点位仍有字段差异，请先处理该项核对')
        store.db.execute('UPDATE inventory_point_links SET target_id=? WHERE phone_id=? AND target_id=?',(target,phone,source))
    store.db.execute('UPDATE inventory_point_archives SET target_id=? WHERE device_id=? AND target_id=?',(target,device,source))
    store.db.execute('INSERT INTO inventory_point_archives VALUES(?,?,?,?,?,?)',
                     (device,source,target,archive,review.encode(original),now()))
    store.db.execute('UPDATE unit_map_points SET point_id=?,unit_type=NULL WHERE device_id=? AND point_id=?',
                     (archive,device,source))


def _resolve_point(store,phone,data,choice):
    device,pid,point = data['device'],data['pid'],data['point']
    target = pid if choice=='different' else choice.removeprefix('same:')
    asset = _read_asset(store,device)
    before,saved = _desktop(store,device,asset)
    historical = data.get('historical') and pid in saved
    require(target in saved if choice!='different' else historical or pid not in saved,'点位记录已变化，请重新核对')
    if historical and target!=pid:
        _archive_point(store,device,pid,target,saved)
    _link_point(store,phone,pid,target)
    values = {target+'.'+k:v for k,v in point.items()}
    vals = {'name':data['name'], **values}
    mapping = _mapping(store,phone)
    previous,pc,legacy = _baseline(mapping[3])
    s = Snapshot(phone,mapping[1],vals,{target:point['owner']},mapping[2])
    merged = _merge_fields(store,device,s,previous,pc,legacy,before,only=values)
    warnings = []
    _apply_points(store,device,s,merged,saved,warnings)
    for msg in warnings: review.notice(store.db,phone,'ownership:'+review.digest(msg),msg)
    final,_ = _desktop(store,device,asset)
    s.fields = values
    _save_baseline(store,s,device,previous,pc,final)


def resolve_review(store, args, live_external=None):
    require(isinstance(args,dict),'核对选项格式无效')
    value = text(args.get('id'),'核对项',True,140)
    choice = text(args.get('choice'),'处理方式',True,260)
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        row = store.db.execute('SELECT phone_id,scope,nonce,kind,data FROM inventory_reviews WHERE nonce=?',
                               (value.split('.')[0],)).fetchone()
        if not row:
            raise Conflict('核对项已处理或已更新，请刷新')
        entry = _details(store,row,live_external)
        if entry['id']!=value:
            raise Conflict('资料已变化，请刷新后重新核对')
        require(choice in [o['value'] for o in entry['options']],'所选处理方式无效')
        phone,scope,_,kind,raw = row
        data = json.loads(raw)
        review.clear(store.db,phone,scope)
        if kind=='notice':
            store.db.execute('INSERT OR REPLACE INTO inventory_review_ack VALUES(?,?,?)',(phone,scope,data['signature']))
        elif choice=='ack':
            pass
        elif kind=='field':
            _resolve_field(store,row,data,choice)
        elif kind=='point':
            _resolve_point(store,phone,data,choice)
        else:
            snapshot = Snapshot(**data['snapshot'])
            state = store.state()['state']
            assets = _state_assets(state)
            candidates = _device_candidates(store,data,live_external)
            ext = _external(store,candidates.values())
            if _import_one(store,state,assets,ext,snapshot,_report(),{},choice):
                store._save(state)
        return {'reviews':_reviews(store,live_external=live_external)}
