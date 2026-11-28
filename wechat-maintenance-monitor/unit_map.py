"""机组示意图的人工标注保存在本机工作台，设备身份沿用台账或 ECM 的内部 ID。"""
import json
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ecm_adapter import ECMUnavailable
from workbench import Conflict, require, text

TEMPLATE_PATH = Path(__file__).with_name('web') / 'unit-points.json'
CATALOG = json.loads(TEMPLATE_PATH.read_text(encoding='utf-8'))
SHARED = {point['id']: point for point in CATALOG['shared']}
DAMPERS = CATALOG['dampers']
DAMPER_IDS = {p['id'] for p in DAMPERS.values()}
AIR_IDS = SHARED.keys() | DAMPER_IDS
DEFAULT_AIR = {'label': '', 'connection': 'unknown'}
CONNECTIONS = ('unknown', 'outdoor', 'return', 'mixed')
PIPE_ZONES = {'water': ('water-supply', 'water-return'), 'dx': ('liquid-line', 'gas-line'),
              'legacy': ('water-in', 'water-out')}
KINDS = ('component', 'pressure', 'temperature', 'other')
STATUSES = ('uninspected', 'normal', 'fault')
VALVE_PART_IDS = ('water-valve-body', 'water-valve-actuator')
OLD_VALVE_ID = 'water-control-valve'
FIELD_NAMES = {'name':'名称','status':'检查状态','note':'备注','zone':'安装位置','kind':'类别',
               'label':'现场叫法','connection':'实际接管','controller':'控制器','layout':'柜体布置'}


class FormConflict(Conflict):
    def __init__(self, current, fields, point):
        super().__init__('其他记录也改了' + '、'.join(FIELD_NAMES[k] for k in fields) + '，请核对最新值后再保存。')
        self.detail = {'currentPoint' if point else 'currentConfig': current, 'fields': fields}


def merge_form(draft, opened, current, point=False):
    require(isinstance(opened, dict) and all(k in opened for k in draft), '缺少打开表单时的原始值，请重新打开')
    conflicts = [k for k in draft if draft[k] != opened[k] and current[k] not in (opened[k], draft[k])]
    if conflicts:
        raise FormConflict(current, conflicts, point)
    return {k: current[k] if draft[k] == opened[k] else draft[k] for k in draft}


def _asset(source, row):
    asset = {'id': source + ':' + row['id'], 'source': source, 'name': row['name'],
             'code': row.get('code') or '', 'location': row.get('location') or ''}
    if source == 'ecm':
        metadata = row.get('metadata')
        mode = metadata.get('mode') if isinstance(metadata, dict) else None
        asset.update(cached=False, ecmMode=mode if isinstance(mode, str) else None)
    return asset


def _saved_ecm_devices(store):
    rows = store.db.execute('SELECT id, name, code, location, mode FROM unit_map_ecm_devices ORDER BY name, id')
    return {key: {'id': key, 'name': name, 'code': code, 'location': location, 'source': 'ecm',
                  'cached': True, 'ecmMode': mode}
            for key, name, code, location, mode in rows}


def cache_ecm_device(store, asset):
    store.db.execute("""
        INSERT INTO unit_map_ecm_devices(id,name,code,location,mode) VALUES(?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET name=excluded.name,code=excluded.code,location=excluded.location,
          mode=COALESCE(excluded.mode,unit_map_ecm_devices.mode)
    """, (asset['id'], asset['name'], asset['code'], asset['location'], asset.get('ecmMode') or None))


def external_directory(store, ecm, refresh_cache=False):
    external = _saved_ecm_devices(store)
    unavailable = False
    if ecm.enabled:
        try:
            changed = []
            for device in ecm.get('/devices')['items']:
                asset = _asset('ecm', device)
                cached = external.get(asset['id'])
                if cached:
                    if not asset['ecmMode']:
                        asset['ecmMode'] = cached['ecmMode']
                    if any(asset[k] != cached[k] for k in ('name','code','location','ecmMode')):
                        changed.append(asset)
                external[asset['id']] = asset
            # Refresh only identities that already own local observations. No network I/O under a write lock.
            if refresh_cache and changed:
                with store.db:
                    for asset in changed:
                        cache_ecm_device(store, asset)
        except ECMUnavailable:
            unavailable = True
    return external, unavailable


def devices(store, ecm, refresh_cache=False, external_snapshot=None):
    external, unavailable = external_snapshot if external_snapshot is not None else external_directory(store, ecm, refresh_cache)
    local = [_asset('local', d) for d in store.state()['state']['devices']]
    types = dict(store.db.execute('SELECT device_id,unit_type FROM unit_map_types'))
    air = {key: {'label': label, 'connection': connection} for key, label, connection in
           store.db.execute('SELECT device_id,label,connection FROM unit_map_air')}
    rows = local + list(external.values())
    for asset in rows:
        asset['type'] = types.get(asset['id'])
        asset['air'] = air.get(asset['id'], DEFAULT_AIR)
    return {'devices': rows, 'ecmUnavailable': unavailable}


def _resolve(store, ecm, key):
    key = text(key, '设备编号', True, 250)
    source, _, identifier = key.partition(':')
    require(identifier and source in ('local', 'ecm'), '请选择已登记的设备')
    if source == 'local':
        rows = store.state()['state']['devices']
    else:
        saved = _saved_ecm_devices(store).get(key)
        if saved:
            return saved
        require(ecm.enabled, '请选择已登记的设备')
        rows = ecm.get('/devices')['items']
    row = next((item for item in rows if item['id'] == identifier), None)
    require(row is not None, '设备不存在，请重新选择')
    return _asset(source, row)


def _current_type(store, key):
    row = store.db.execute('SELECT unit_type FROM unit_map_types WHERE device_id=?', (key,)).fetchone()
    return row[0] if row else None


def _current_air(store, key):
    row = store.db.execute('SELECT label,connection FROM unit_map_air WHERE device_id=?', (key,)).fetchone()
    return {'label': row[0], 'connection': row[1]} if row else DEFAULT_AIR


def _template(unit_type, connection):
    if unit_type is None and connection == 'unknown':
        return {}
    points = dict(SHARED)
    if unit_type != 'legacy':
        for branch, point in DAMPERS.items():
            if connection in ('mixed', branch):
                points[point['id']] = point
    if unit_type is not None:
        points.update((point['id'], point) for point in CATALOG[unit_type])
    return points


def _valve_zone(store, key):
    # A recorded part sets the assembly location. Existing whole-valve records
    # supply the initial location only until a part is first saved.
    row = store.db.execute("""
        SELECT zone FROM unit_map_points WHERE device_id=? AND unit_type='water'
          AND point_id IN (?,?,?) AND zone IN ('water-return','water-supply')
        ORDER BY (point_id = ?), point_id LIMIT 1
    """, (key, *VALVE_PART_IDS, OLD_VALVE_ID, OLD_VALVE_ID)).fetchone()
    return row[0] if row else 'water-return'


def _view(store, key):
    unit_type = _current_type(store, key)
    air = _current_air(store, key)
    controller, layout = store.db.execute(
        'SELECT controller,layout FROM unit_map_cabinets WHERE device_id=?', (key,)
    ).fetchone() or ('unknown', 'unknown')
    result = {point_id: dict(item, status='uninspected', note='') for point_id, item in
              _template(unit_type, air['connection']).items()}
    legacy = []
    saved_air = []
    rows = store.db.execute("""
        SELECT point_id, name, zone, kind, status, note, unit_type FROM unit_map_points
        WHERE device_id=? AND (unit_type IS NULL OR unit_type=?) ORDER BY rowid
    """, (key, unit_type))
    for point_id, name, zone, kind, status, note, owner in rows:
        point = dict(id=point_id, name=name, zone=zone, kind=kind, status=status, note=note)
        if owner is None and point_id in AIR_IDS:
            saved_air.append(point)
        if (owner is None and point_id not in AIR_IDS) or (owner == 'water' and point_id == OLD_VALVE_ID):
            legacy.append(point)
        elif owner is not None or point_id in result:
            result[point_id] = point
    if unit_type == 'water':
        zone = _valve_zone(store, key)
        for part_id in VALVE_PART_IDS:
            result[part_id]['zone'] = zone
    return {'type': unit_type, 'air': air, 'cabinet': {'controller': controller, 'layout': layout},
            'points': list(result.values()),
            'savedAirPoints': saved_air, 'legacyPoints': legacy}


def points(store, ecm, key):
    device = _resolve(store, ecm, key)
    with store.db:
        store.db.execute('BEGIN')
        return _view(store, device['id'])


@contextmanager
def _write_device(store, ecm, device_id):
    key = text(device_id, '设备编号', True, 250)
    # An uncached ECM directory lookup must not hold a SQLite write lock.
    external = _resolve(store, ecm, key) if key.startswith('ecm:') else None
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        if external:
            if not external.get('cached'):
                cache_ecm_device(store, external)
        else:
            _resolve(store, ecm, key)
        yield key


def set_type(store, ecm, body):
    unit_type = body.get('type')
    require(unit_type in ('water', 'dx'), '请选择水机组或氟冷机组')
    with _write_device(store, ecm, body.get('deviceId')) as key:
        if 'openedType' in body and _current_type(store,key) not in (body['openedType'],unit_type):
            raise Conflict('其他记录已修改冷却方式，请刷新机组图后重新选择。')
        store.db.execute("""
            INSERT INTO unit_map_types(device_id,unit_type) VALUES(?,?)
            ON CONFLICT(device_id) DO UPDATE SET unit_type=excluded.unit_type
        """, (key, unit_type))
        return _view(store, key)


def _air_fields(body):
    require(isinstance(body, dict), '风路设置格式无效')
    label = text(body.get('label'), '现场名称', maximum=80)
    connection = body.get('connection')
    require(connection in CONNECTIONS, '进风接管方式无效')
    return {'label': label, 'connection': connection}


def _save_air(store, key, air):
    store.db.execute("""
        INSERT INTO unit_map_air(device_id,label,connection) VALUES(?,?,?)
        ON CONFLICT(device_id) DO UPDATE SET label=excluded.label,connection=excluded.connection
    """, (key, air['label'], air['connection']))


def _merge_opened_air(store, key, draft, opened, current):
    try:
        return merge_form(draft, opened, current)
    except FormConflict as error:
        # The active point list changes with the connection. Send it with the values under review.
        error.detail['view'] = _view(store, key)
        raise


def set_air(store, ecm, body):
    air = _air_fields(body)
    with _write_device(store, ecm, body.get('deviceId')) as key:
        if 'opened' in body:
            air = _merge_opened_air(store, key, air, body['opened'], _current_air(store,key))
        _save_air(store, key, air)
        return _view(store, key)


def set_cabinet(store, ecm, body):
    controller, layout = body.get('controller'), body.get('layout')
    require(controller in ('unknown', 'ddc', 'plc'), '控制器类型无效')
    require(layout in ('unknown', 'separate', 'combined'), '柜体布局无效')
    with _write_device(store, ecm, body.get('deviceId')) as key:
        if 'opened' in body:
            draft = {'controller':controller, 'layout':layout}
            current = _view(store,key)['cabinet']
            merged = merge_form(draft, body['opened'], current)
            controller, layout = merged['controller'], merged['layout']
        store.db.execute("""
            INSERT INTO unit_map_cabinets(device_id,controller,layout) VALUES(?,?,?)
            ON CONFLICT(device_id) DO UPDATE SET controller=excluded.controller,layout=excluded.layout
        """, (key, controller, layout))
        return _view(store, key)


def save_point(store, ecm, body):
    group = body.get('type', 'legacy')
    if 'type' in body:
        require(group in (None, 'water', 'dx'), '机组类型无效')
    name = text(body.get('name'), '点位名称', True, 80)
    note = text(body.get('note'), '备注', maximum=1000)
    zone, kind, status = (body.get(field) for field in ('zone', 'kind', 'status'))
    require(zone in ('air-in', 'air-out', 'body') + PIPE_ZONES.get(group, ()) and
            kind in KINDS and status in STATUSES, '区域、类别或状态无效')
    point_id = text(body['id'], '点位编号', True, 200) if 'id' in body else uuid4().hex
    valve_part = group == 'water' and point_id in VALVE_PART_IDS
    if valve_part and 'openedValveZone' in body:
        require(body['openedValveZone'] in PIPE_ZONES['water'], '编辑时的阀门位置无效')
    point = dict(id=point_id, name=name, zone=zone, kind=kind, status=status, note=note)
    owner = None if group == 'legacy' or point_id in AIR_IDS else group
    proposed_air = _air_fields(body['air']) if 'air' in body else None
    if proposed_air is not None:
        require(group != 'legacy' and point_id in AIR_IDS, '风路和标注只能一并保存到预览新增的固定风路点')
    with _write_device(store, ecm, body.get('deviceId')) as key:
        if group != 'legacy' and group != _current_type(store, key):
            raise Conflict('机组类型已变化，请重新打开机组图后再保存')
        current_air = _current_air(store, key)
        if proposed_air is not None and 'openedAir' in body:
            proposed_air = _merge_opened_air(store, key, proposed_air, body['openedAir'], current_air)
        guarded_preview = 'openedAir' in body and 'openedPoint' in body
        if proposed_air is not None and not guarded_preview and point_id in _template(group, current_air['connection']):
            if proposed_air == current_air:
                # Replaying a successful request leaves both records unchanged.
                view = _view(store, key)
                if point in view['savedAirPoints']:
                    return {'point': point, 'view': view}
            raise Conflict('此点位已在当前风路中，请刷新后保存标注')
        active_air = proposed_air if proposed_air is not None else current_air
        template = _template(group, active_air['connection']).get(point_id)
        old_valve = group == 'water' and point_id == OLD_VALVE_ID
        if old_valve:
            # Version 5 clients can update the history of the complete valve.
            template = {'zone': 'water-return', 'kind': 'component'}
        if point_id in DAMPER_IDS and template is None:
            if group == 'legacy':
                raise Conflict('请从机组图的进风接管位置选择这只风阀')
            raise Conflict('当前接管方式不包含这只风阀，请重新打开机组图')
        require(group is not None or template, '未确认冷却方式时只能修改已显示的固定风路部件')
        if template:
            allowed_zones = (template['zone'],)
            if valve_part or old_valve:
                allowed_zones = PIPE_ZONES['water']
            require(zone in allowed_zones and kind == template['kind'], '此预设点位不支持所选区域或类别')
        existing = store.db.execute('SELECT unit_type,name,zone,kind,status,note FROM unit_map_points WHERE device_id=? AND point_id=?',
                                    (key, point_id)).fetchone()
        if existing is not None:
            require(existing[0] == owner, '这个点位属于另一类机组图')
        if 'id' in body:
            require(template or existing is not None, '此设备没有这个点位')
        if proposed_air is not None:
            _save_air(store, key, proposed_air)
        if 'openedPoint' in body:
            opened = body['openedPoint']
            require(isinstance(opened, dict) and opened.get('id') == point_id, '打开的点位已变化，请重新选择')
            fields = ('name','zone','kind','status','note')
            current = dict(zip(fields, existing[1:])) if existing else dict(template, status='uninspected', note='')
            current.update(id=point_id)
            if valve_part:
                current['zone'] = _valve_zone(store,key)
            point.update(merge_form({k:point[k] for k in fields}, opened, current, point=True))
            name, zone, kind, status, note = (point[k] for k in fields)
        elif valve_part and body.get('openedValveZone') == zone:
            # Status/name/note edits keep the latest location set by either part.
            zone = _valve_zone(store, key)
            point['zone'] = zone
        store.db.execute("""
            INSERT INTO unit_map_points(device_id,point_id,name,zone,kind,status,note,unit_type)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(device_id,point_id) DO UPDATE SET
                name=excluded.name, zone=excluded.zone, kind=excluded.kind,
                status=excluded.status, note=excluded.note
        """, (key, point_id, name, zone, kind, status, note, owner))
        if valve_part:
            store.db.execute("""
                UPDATE unit_map_points SET zone=? WHERE device_id=? AND unit_type='water'
                  AND point_id IN (?,?) AND zone<>?
            """, (zone, key, *VALVE_PART_IDS, zone))
        if proposed_air is not None or 'openedPoint' in body:
            return {'point': point, 'view': _view(store, key)}
    return point
