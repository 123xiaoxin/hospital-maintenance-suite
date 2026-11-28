"""工作台事务：微信原文、台账、核对关联共用一个 SQLite 文件。"""
import copy
import json
import re
from datetime import date, timedelta
from uuid import uuid4

from core import Store, now

COLLECTIONS = ('devices', 'orders', 'plans', 'replacements', 'todos', 'logs')
FIELDS = {
    'devices': ('name', 'code', 'dept', 'location', 'model', 'type', 'status', 'installDate', 'nextMaintain', 'vendor', 'contact', 'notes'),
    'orders': ('deviceId', 'type', 'status', 'date', 'location', 'assignee', 'fault', 'process', 'parts', 'result', 'duration', 'nextRemind'),
    'plans': ('deviceId', 'cycle', 'lastDone', 'nextDue', 'notes'),
    'replacements': ('name', 'deviceId', 'device', 'cycleDays', 'lastReplaced', 'notes'),
    'todos': ('title', 'due', 'priority', 'source', 'done'),
    'logs': ('date', 'title', 'content', 'orderIds'),
}


class Invalid(ValueError):
    pass


class Conflict(Invalid):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def text(value, name, required=False, maximum=20000):
    require(isinstance(value, str), f'{name}需为文字')
    value = value.strip()
    require(len(value) <= maximum and (value or not required), f'{name}为空或过长')
    return value


def day(value, name, required=False):
    value = text(value, name, required, 10)
    if value:
        try:
            require(date.fromisoformat(value).isoformat() == value, f'{name}日期无效')
        except ValueError:
            raise Invalid(f'{name}日期无效，需 YYYY-MM-DD') from None
    return value


def validate(collection, record, state):
    require(collection in COLLECTIONS and isinstance(record, dict), '记录格式无效')
    result = {}
    for key in FIELDS[collection]:
        if key in ('duration', 'cycleDays'):
            value = record.get(key, 30 if key == 'cycleDays' else 0)
            require(type(value) in (int, float) and 0 <= value <= 100000, f'{key}数值无效')
            require(key != 'cycleDays' or (value >= 1 and int(value) == value), '配件周期须为正整数')
            result[key] = value
        elif key == 'done':
            require(type(record.get(key, False)) is bool, '待办完成状态无效')
            result[key] = record.get(key, False)
        elif key == 'orderIds':
            ids = record.get(key, [])
            require(isinstance(ids, list) and all(isinstance(i, str) for i in ids), '关联工单格式无效')
            require(set(ids) <= {o['id'] for o in state['orders']}, '关联工单不存在')
            result[key] = list(dict.fromkeys(ids))
        else:
            result[key] = text(record.get(key, ''), key)
    for key in ('date', 'due', 'installDate', 'nextMaintain', 'nextRemind', 'lastDone', 'nextDue', 'lastReplaced'):
        if key in result:
            result[key] = day(result[key], key, key in ('date', 'nextDue', 'lastReplaced'))
    if 'deviceId' in result:
        require(not result['deviceId'] or result['deviceId'] in {d['id'] for d in state['devices']}, '选择的设备不存在')
    required = {'devices':'name', 'orders':'fault', 'replacements':'name', 'todos':'title', 'logs':'content'}
    if collection in required:
        text(result[required[collection]], required[collection], True)
    if collection == 'devices':
        require(result['status'] in ('在用', '停用', '维修中'), '设备状态无效')
    if collection == 'orders':
        require(result['type'] in ('报修', '保养', '巡检', '安装'), '工单类型无效')
        require(result['status'] in ('待处理', '处理中', '已完成'), '工单状态无效')
        require(result['status'] != '已完成' or result['result'], '完成工单需填写处理结果')
    if collection == 'plans':
        require(result['deviceId'], '保养计划需选择设备')
        require(result['cycle'] in ('周', '月', '季', '半年', '年'), '保养周期无效')
    if collection == 'todos':
        require(result['priority'] in ('高', '中', '低'), '优先级无效')
    return result


def suggest(raw, devices):
    # 否定优先；自动草稿始终待处理，完成仅在人工确认时写入。
    negative = bool(re.search(r'未.{0,3}(完成|修好|恢复|处理)|不正常|没有.{0,3}(修好|完成)|仍.{0,3}(故障|报警)|还没', raw))
    feedback = not negative and any(x in raw for x in ('修好了', '已修复', '已完成', '恢复正常', '维修完成'))
    matches = [d for d in devices if (d.get('code') and d['code'].lower() in raw.lower()) or (d.get('name') and d['name'] in raw)]
    return {'deviceId': matches[0]['id'] if len(matches) == 1 else '', 'type': '巡检' if '巡检' in raw else ('保养' if '保养' in raw else '报修'),
            'status':'待处理', 'fault':raw[:1000], 'date':'', 'location':'', 'assignee':'', 'process':'', 'parts':'', 'result':'', 'duration':0, 'nextRemind':'',
            'feedback':feedback, 'note':'检测到完工表述，请关联原工单并核实结果。' if feedback else '请核对事项、日期和设备；未识别字段保持空白。'}


class Workbench(Store):
    def __init__(self, path):
        super().__init__(path)
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS workbench_state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS inbox_decisions (message_id INTEGER PRIMARY KEY, action TEXT NOT NULL, target_id TEXT NOT NULL, created_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS external_logs (source_key TEXT PRIMARY KEY, source_path TEXT NOT NULL, content_hash TEXT NOT NULL, log_date TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL, imported_at TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS measurements (device_id TEXT NOT NULL,timestamp TEXT NOT NULL,point TEXT NOT NULL,value REAL NOT NULL,unit TEXT NOT NULL,source TEXT NOT NULL,PRIMARY KEY(device_id,timestamp,point));
          CREATE TABLE IF NOT EXISTS field_notes (id TEXT PRIMARY KEY,device_id TEXT NOT NULL,phenomenon TEXT NOT NULL,hypothesis TEXT NOT NULL,conclusion TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,resolved_at TEXT NOT NULL DEFAULT '');
          CREATE TABLE IF NOT EXISTS field_settings (id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS unit_map_points (
              device_id TEXT NOT NULL, point_id TEXT NOT NULL, name TEXT NOT NULL,
              zone TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL,
              unit_type TEXT, PRIMARY KEY(device_id,point_id)
          );
          CREATE TABLE IF NOT EXISTS unit_map_types (
              device_id TEXT PRIMARY KEY, unit_type TEXT NOT NULL CHECK(unit_type IN ('water','dx'))
          );
          CREATE TABLE IF NOT EXISTS unit_map_air (
              device_id TEXT PRIMARY KEY, label TEXT NOT NULL,
              connection TEXT NOT NULL CHECK(connection IN ('unknown','outdoor','return','mixed'))
          );
          CREATE TABLE IF NOT EXISTS unit_map_cabinets (
              device_id TEXT PRIMARY KEY,
              controller TEXT NOT NULL CHECK(controller IN ('unknown','ddc','plc')),
              layout TEXT NOT NULL CHECK(layout IN ('unknown','separate','combined'))
          );
          CREATE TABLE IF NOT EXISTS unit_map_ecm_devices (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, code TEXT NOT NULL, location TEXT NOT NULL, mode TEXT
          );
          CREATE TABLE IF NOT EXISTS inventory_mobile_devices (
              phone_id TEXT PRIMARY KEY, device_id TEXT, revision INTEGER NOT NULL,
              fingerprint TEXT NOT NULL, baseline TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS inventory_reviews (
              phone_id TEXT NOT NULL, scope TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE,
              kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(phone_id,scope)
          );
          CREATE TABLE IF NOT EXISTS inventory_review_ack (
              phone_id TEXT NOT NULL, scope TEXT NOT NULL, signature TEXT NOT NULL, PRIMARY KEY(phone_id,scope)
          );
          CREATE TABLE IF NOT EXISTS inventory_point_links (
              phone_id TEXT NOT NULL, mobile_id TEXT NOT NULL, target_id TEXT NOT NULL,
              PRIMARY KEY(phone_id,mobile_id), UNIQUE(phone_id,target_id)
          );
          CREATE TABLE IF NOT EXISTS inventory_ecm_status (
              device_id TEXT PRIMARY KEY, status TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS inventory_legacy_bindings (phone_id TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS inventory_point_archives (
              device_id TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL, archive_id TEXT NOT NULL,
              original TEXT NOT NULL, archived_at TEXT NOT NULL, PRIMARY KEY(device_id,source_id)
          );
        ''')
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO workbench_state VALUES(1,0,?)', (json.dumps({c:[] for c in COLLECTIONS}),))
            self.db.execute('INSERT OR IGNORE INTO field_settings VALUES(1,?)',(json.dumps({'software':'','controller':'','method':'unknown','notes':''}),))
            # Existing rows retain NULL ownership. Only the four fixed air-path IDs
            # are common to both diagrams; other untyped records keep their old meaning.
            if not any(column[1] == 'unit_type' for column in self.db.execute('PRAGMA table_info(unit_map_points)')):
                self.db.execute('ALTER TABLE unit_map_points ADD COLUMN unit_type TEXT')
            if not any(column[1] == 'mode' for column in self.db.execute('PRAGMA table_info(unit_map_ecm_devices)')):
                self.db.execute('ALTER TABLE unit_map_ecm_devices ADD COLUMN mode TEXT')

    def state(self):
        row = self.db.execute('SELECT revision,payload FROM workbench_state WHERE id=1').fetchone()
        return {'revision':row[0], 'state':json.loads(row[1])}

    def _begin(self, expected):
        self.db.execute('BEGIN IMMEDIATE')
        result = self.state()
        if type(expected) is not int or expected != result['revision']:
            raise Conflict('台账已更新，请刷新后重新确认；本次没有写入')
        return result['state']

    def _save(self, state):
        self.db.execute('UPDATE workbench_state SET revision=revision+1,payload=? WHERE id=1', (json.dumps(state, ensure_ascii=False),))

    def upsert(self, body):
        collection, identifier = body.get('collection'), body.get('id')
        require(collection in COLLECTIONS, '记录类型无效')
        with self.db:
            state = self._begin(body.get('revision'))
            old = next((r for r in state[collection] if r['id'] == identifier), None) if identifier else None
            incoming=body.get('record')
            require(isinstance(incoming,dict),'记录格式无效')
            record = validate(collection,dict(old or {},**incoming),state)
            if collection=='devices' and record['code']:
                require(not any(d['id']!=identifier and d.get('code')==record['code'] for d in state['devices']),'设备编号已存在，请使用同一台设备')
            if identifier:
                require(old is not None, '记录不存在')
                old.update(record)
                old['updatedAt'] = now()
            else:
                identifier = uuid4().hex
                state[collection].insert(0, dict(record, id=identifier, createdAt=now()))
            self._save(state)
        return dict(self.state(), id=identifier)

    def delete(self, body):
        collection, identifier = body.get('collection'), body.get('id')
        require(collection in COLLECTIONS, '记录类型无效')
        with self.db:
            state = self._begin(body.get('revision'))
            require(any(x['id'] == identifier for x in state[collection]), '记录不存在')
            if collection == 'devices':
                require(not any(r.get('deviceId') == identifier for c in ('orders','plans','replacements') for r in state[c]), '此设备有关联记录，请先调整关联')
                require(not self.db.execute('SELECT 1 FROM measurements WHERE device_id=? LIMIT 1',(identifier,)).fetchone() and not self.db.execute('SELECT 1 FROM field_notes WHERE device_id=? LIMIT 1',(identifier,)).fetchone(),'此设备有测量数据或异常记录，不能删除')
                self.db.execute('DELETE FROM unit_map_points WHERE device_id=?', ('local:' + identifier,))
                self.db.execute('DELETE FROM unit_map_types WHERE device_id=?', ('local:' + identifier,))
                self.db.execute('DELETE FROM unit_map_air WHERE device_id=?', ('local:' + identifier,))
                self.db.execute('DELETE FROM unit_map_cabinets WHERE device_id=?', ('local:' + identifier,))
                # Keep only the phone identity/version after an intentional local deletion.
                self.db.execute('DELETE FROM inventory_point_archives WHERE device_id=?', ('local:'+identifier,))
                for table in ('inventory_point_links', 'inventory_reviews', 'inventory_review_ack','inventory_legacy_bindings'):
                    self.db.execute(f'DELETE FROM {table} WHERE phone_id IN '
                                    '(SELECT phone_id FROM inventory_mobile_devices WHERE device_id=?)', (identifier,))
                self.db.execute("UPDATE inventory_mobile_devices SET device_id=NULL,baseline='{}' WHERE device_id=?",
                                (identifier,))
            if collection == 'orders':
                require(not any(identifier in r.get('orderIds',[]) for r in state['logs']), '此工单已关联工作日志，请先调整日志关联')
            state[collection] = [x for x in state[collection] if x['id'] != identifier]
            self._save(state)
        return self.state()

    def inbox(self, query='', status='pending', page=1):
        require(status in ('pending','processed','all'), '收件箱状态无效')
        query = query.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        where = "(m.raw LIKE ? ESCAPE '\\' OR m.group_name LIKE ? ESCAPE '\\')"
        if status == 'pending':
            where += ' AND d.message_id IS NULL'
        if status == 'processed':
            where += ' AND d.message_id IS NOT NULL'
        args = (f'%{query}%', f'%{query}%')
        total = self.db.execute('SELECT COUNT(*) FROM messages m LEFT JOIN inbox_decisions d ON m.id=d.message_id WHERE '+where,args).fetchone()[0]
        cursor = self.db.execute('SELECT m.*,d.action,d.target_id FROM messages m LEFT JOIN inbox_decisions d ON m.id=d.message_id WHERE '+where+' ORDER BY m.id DESC LIMIT 50 OFFSET ?', (*args, (page-1)*50))
        names = [c[0] for c in cursor.description]
        rows = [dict(zip(names, r)) for r in cursor]
        pending = self.db.execute('SELECT COUNT(*) FROM messages m LEFT JOIN inbox_decisions d ON m.id=d.message_id WHERE d.message_id IS NULL').fetchone()[0]
        return {'rows':rows, 'total':total, 'pending':pending, 'page':page}

    def confirm(self, body):
        ids = body.get('messageIds', [])
        action = body.get('action')
        require(isinstance(ids, list) and 1 <= len(ids) <= 50 and all(type(i) is int and i > 0 for i in ids), '请选择 1–50 条消息')
        require(len(ids) == len(set(ids)), '消息编号重复')
        require(action in ('orders','todos','append','ignore'), '确认动作无效')
        with self.db:
            state = self._begin(body.get('revision'))
            sources = []
            for identifier in ids:
                if self.db.execute('SELECT 1 FROM inbox_decisions WHERE message_id=?',(identifier,)).fetchone():
                    raise Conflict('消息已经处理，请刷新收件箱；未重复入库')
                row = self.db.execute('SELECT group_name,observed_at,raw,alignment FROM messages WHERE id=?',(identifier,)).fetchone()
                require(row is not None, '消息不存在')
                sources.append({'messageId':identifier,'group':row[0],'observedAt':row[1],'raw':row[2],'alignment':row[3]})
            target = ''
            if action in ('orders','todos'):
                record = validate(action, body.get('record'), state)
                target = uuid4().hex
                state[action].insert(0, dict(record, id=target, createdAt=now(), sources=sources))
            elif action == 'append':
                target = body.get('targetId')
                order = next((o for o in state['orders'] if o['id'] == target), None)
                require(order is not None, '请选择关联工单')
                feedback = text(body.get('feedback',''), '处理反馈', True)
                new_status = body.get('status', order['status'])
                result = text(body.get('result',order['result']), '处理结果')
                validate('orders', dict(order, status=new_status, result=result), state)
                order.update(status=new_status, result=result, updatedAt=now())
                order.setdefault('updates', []).append({'confirmedAt':now(),'date':day(body.get('date',''),'反馈日期',True),'text':feedback,'sources':sources})
                order.setdefault('sources', []).extend(sources)
            for identifier in ids:
                self.db.execute('INSERT INTO inbox_decisions VALUES(?,?,?,?)',(identifier,action,target,now()))
                self.db.execute('UPDATE messages SET review=? WHERE id=?', ('已忽略' if action == 'ignore' else '已核对',identifier))
            self._save(state)
        return dict(self.state(), id=target)

    def import_legacy(self, body):
        incoming = body.get('data')
        require(isinstance(incoming,dict) and isinstance(incoming.get('devices'),list) and isinstance(incoming.get('orders'),list), '请选择原工作台导出的 JSON 备份')
        with self.db:
            state = self._begin(body.get('revision'))
            count = 0
            for collection in COLLECTIONS:
                rows = incoming.get(collection, [])
                require(isinstance(rows,list) and len(rows) <= 20000, '导入记录过多或格式无效')
                existing = {r['id'] for r in state[collection]}
                for original in rows:
                    require(isinstance(original,dict), '导入记录格式无效')
                    identifier = text(original.get('id',''), '记录编号', True, 200)
                    require(identifier not in existing, '记录编号重复，可能已导入过；整批未写入')
                    record = copy.deepcopy(original)
                    # 老原型允许已完成但结果空白，保留明确的历史说明。
                    if collection == 'orders' and record.get('status') == '已完成' and not record.get('result'):
                        record['result'] = '原工作台标记为已完成，未填写结果（待核实）'
                    validated = validate(collection,record,state)
                    state[collection].append(dict(validated,id=identifier,importedAt=now()))
                    existing.add(identifier)
                    count += 1
            self._save(state)
        return dict(self.state(), imported=count)

    def finish_plan(self, body):
        with self.db:
            state = self._begin(body.get('revision'))
            plan = next((p for p in state['plans'] if p['id'] == body.get('id')),None)
            require(plan is not None,'保养计划不存在')
            done_day = day(body.get('date',''),'完成日期',True)
            result = text(body.get('result',''),'保养结果',True)
            next_due = (date.fromisoformat(done_day)+timedelta(days={'周':7,'月':30,'季':91,'半年':182,'年':365}[plan['cycle']])).isoformat()
            state['orders'].insert(0, {'id':uuid4().hex,'deviceId':plan['deviceId'],'type':'保养','status':'已完成','date':done_day,'fault':'计划保养','process':plan['notes'],'parts':'','result':result,'duration':0,'nextRemind':next_due,'createdAt':now()})
            plan.update(lastDone=done_day,nextDue=next_due)
            for device in state['devices']:
                if device['id'] == plan['deviceId']:
                    device['nextMaintain'] = next_due
            self._save(state)
        return self.state()

    def adopt_external(self, body):
        from openclaw_logs import ledger_rows
        with self.db:
            state = self._begin(body.get('revision'))
            key = text(body.get('sourceKey',''),'日志来源',True,300)
            external_id = text(body.get('externalId',''),'原工单编号',True,100)
            source = self.db.execute('SELECT source_path,content FROM external_logs WHERE source_key=?',(key,)).fetchone()
            require(source is not None,'尚未同步来源台账')
            matches = [r for r in ledger_rows(source[1]) if r['externalId'] == external_id and r['date'] == body.get('sourceDate')]
            require(len(matches) == 1,'原工单不存在或编号重复，需人工核查来源')
            original = matches[0]
            source_id = key+':'+original['date']+':'+external_id
            require(not any(o.get('externalSource',{}).get('key') == source_id for o in state['orders']),'此原工单已建立本地跟进，请打开已有记录')
            record = validate('orders',body.get('record'),state)
            identifier = uuid4().hex
            state['orders'].insert(0,dict(record,id=identifier,createdAt=now(),externalSource={'key':source_id,'externalId':external_id,'path':source[0],'raw':original['raw'],'status':original['status']}))
            self._save(state)
        return dict(self.state(),id=identifier)
