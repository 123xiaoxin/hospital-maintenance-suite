"""Evidence-backed offline assets using the existing Store and Topology models."""
import hashlib
import json
import re

from ..storage import json_text, required_text, reject_secrets, utc_now
from ..topology import Topology, stable_id
from ..wincc_engineering import load_json
from .runtime import isolated_path

SCHEMA = '''
CREATE TABLE IF NOT EXISTS hw_projects(id TEXT PRIMARY KEY, source_key TEXT UNIQUE NOT NULL,
 canonical_sha256 TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hw_objects(id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES hw_projects(id),
 kind TEXT NOT NULL, native_key TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hw_points(point_id TEXT PRIMARY KEY REFERENCES measurement_points(id),
 project_id TEXT NOT NULL REFERENCES hw_projects(id), logical_name TEXT NOT NULL, definition TEXT,
 UNIQUE(project_id,logical_name));
CREATE TABLE IF NOT EXISTS hw_bindings(id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES hw_projects(id),
 display_id TEXT NOT NULL REFERENCES topology_nodes(id), point_id TEXT NOT NULL REFERENCES measurement_points(id),
 raw_binding TEXT NOT NULL, review_status TEXT NOT NULL, review_evidence TEXT NOT NULL, reviewer TEXT NOT NULL)
'''


def evidence(value):
    if not isinstance(value, list) or not value or len(value) > 1000:
        raise ValueError('需要有界的非空证据列表')
    for row in value:
        if not isinstance(row, dict) or not re.fullmatch('[0-9a-fA-F]{64}', row.get('sha256', '')):
            raise ValueError('证据缺少 SHA256')
        required_text(row.get('file'), '来源文件', maximum=1000)
        required_text(row.get('method'), '提取方法', maximum=200)
        if row.get('byte_offset') is not None and (type(row['byte_offset']) is not int or row['byte_offset'] < 0):
            raise ValueError('证据字节位置无效')
    reject_secrets(value)
    return value


def parse_catalog(body):
    if not isinstance(body, dict) or set(body) != {'content'}:
        raise ValueError('仅接受离线工程 JSON 正文；不接受路径、地址或采样')
    content = body['content']
    if not isinstance(content, str) or not 0 < len(content.encode('utf-8')) <= 18_000_000:
        raise ValueError('工程正文为空或超过 18 MB')
    data = load_json(content)
    if not isinstance(data, dict) or set(data) - {'schema_version','source_key','source_version','displays','definitions','controllers'}:
        raise ValueError('工程字段无效')
    if data.get('schema_version') != 1:
        raise ValueError('工程格式版本无效')
    for key in ('source_key', 'source_version'):
        required_text(data.get(key), key, maximum=200)
    reject_secrets(data)
    displays = data.get('displays', [])
    definitions, controllers = data.setdefault('definitions', []), data.setdefault('controllers', [])
    if not isinstance(displays, list) or not 1 <= len(displays) <= 500:
        raise ValueError('需要 1..500 个画面')
    if not isinstance(definitions, list) or not isinstance(controllers, list) or len(definitions) > 10000 or len(controllers) > 1000:
        raise ValueError('点表或控制器数量超过限制')
    seen, names, bindings = set(), set(), 0
    for d in displays:
        key = required_text(d.get('file'), '画面来源', maximum=1000)
        if key in seen:
            raise ValueError('重复画面身份')
        seen.add(key)
        if not re.fullmatch('[0-9a-f]{64}', d.get('sha256', '')):
            raise ValueError('画面摘要无效')
        if not isinstance(d.get('bindings'), list):
            raise ValueError('画面绑定必须为列表')
        for b in d['bindings']:
            name = required_text(b.get('logical_name'), '逻辑点名', maximum=200)
            if name != b['logical_name'] or b.get('property') not in ('PV','PointValue','PointState'):
                raise ValueError('逻辑点名或属性无效')
            proof = evidence(b.get('evidence'))
            for field, expected in zip(proof[:2], (name, b['property'])):
                try:
                    raw = bytes.fromhex(field['raw_hex'])
                    consistent = (raw.decode('gbk') == expected == field['text'] and
                                  len(raw) == field['byte_length'])
                except (KeyError, ValueError, UnicodeError, TypeError):
                    consistent = False
                if not consistent:
                    raise ValueError('原始字节与绑定字段不一致')
            if len(proof) < 2:
                raise ValueError('绑定需要点名和属性的两处字节证据')
            if any(p['file'] != d['file'] or p['sha256'] != d['sha256'] for p in proof):
                raise ValueError('画面与绑定来源不一致')
            if b.get('evidence_level') != 'POINT_REFERENCE_FOUND':
                raise ValueError('画面引用不得提升为现场验证')
            names.add(name)
            bindings += 1
    if bindings > 30000:
        raise ValueError('绑定数量超过限制')
    for rows, label in ((definitions, '点定义'), (controllers, '控制器')):
        ids, native_names = set(), set()
        for row in rows:
            identifier = required_text(row.get('native_id'), label+'记录ID', maximum=200)
            name = required_text(row.get('name'), label+'名称', maximum=200)
            if name != row['name'] or identifier in ids or name in native_names:
                raise ValueError('重复或含歧义的点表身份，需人工审核')
            ids.add(identifier); native_names.add(name)
            evidence(row.get('evidence'))
        if rows is definitions:
            names.update(native_names)
    if len(names) > 10000:
        raise ValueError('逻辑点数量超过限制')
    digest = hashlib.sha256(json_text(data).encode()).hexdigest()
    return dict(data, canonical_sha256=digest,
                statistics={'displays':len(displays),'device_candidates':sum(bool(re.match(r'^\d{3}-',d['file'].rsplit('/',1)[-1])) for d in displays),
                            'definitions':len(definitions),'controllers':len(controllers),
                            'points':len(names),'bindings':bindings,'samples':0})


class Engineering:
    def __init__(self, store):
        self.store, self.db, self.topology = store, store.db, Topology(store)

    def projects(self):
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='hw_projects'").fetchone():
            return []
        return [dict(id=r['id'],source_key=r['source_key'],canonical_sha256=r['canonical_sha256'],
                     source_version=json.loads(r['payload'])['source_version'],
                     statistics=json.loads(r['payload'])['statistics'],created_at=r['created_at'])
                for r in self.db.execute('SELECT * FROM hw_projects ORDER BY source_key')]

    def project(self, identifier):
        for row in self.projects():
            if row['id'] == identifier:
                return row
        raise KeyError(identifier)

    def commit(self, parsed, confirm):
        isolated_path(self.store.path)
        if confirm is not True:
            raise ValueError('离线工程提交需要明确确认')
        # Never trust a caller-mutated preview object.
        raw = {k:v for k,v in parsed.items() if k not in ('statistics','canonical_sha256')}
        checked = parse_catalog({'content':json_text(raw)})
        if checked['canonical_sha256'] != parsed.get('canonical_sha256'):
            raise ValueError('预览内容已改变')
        namespace = 'honeywell-engineering:'+parsed['source_key']
        project_id = stable_id('HWP',namespace)
        with self.store.transaction():
            for statement in SCHEMA.split(';'):
                if statement.strip():
                    self.db.execute(statement)
            old = self.db.execute('SELECT * FROM hw_projects WHERE id=?',(project_id,)).fetchone()
            if old:
                if old['canonical_sha256'] != parsed['canonical_sha256']:
                    raise ValueError('同一来源已有不同工程版本；旧档案及审核保留，需独立版本命名空间')
                return {'project_id':project_id,'already_committed':True,'points_added':0,'statistics':parsed['statistics']}
            self.db.execute('INSERT INTO hw_projects VALUES(?,?,?,?,?)',
                            (project_id,namespace,parsed['canonical_sha256'],json_text(parsed),utc_now()))

            def node(kind, key, name, proof, device=None, point=None, level='DISPLAY_ONLY'):
                ext = kind+':'+key
                n = self.topology._write_node({'source_key':namespace,'external_id':ext,
                    'kind':{'source':'gateway','display':'equipment','group':'equipment'}.get(kind,kind),
                    'name':name[:200],'mode':'offline','identification_status':'identified',
                    'confirmed':False,'device_id':device,'point_id':point,
                    'metadata':{'engineering_project_id':project_id,'engineering_kind':kind,
                        'logical_only':True,'identity_scope':'CONFIGURATION_ONLY','physical_identity_status':'UNVERIFIED',
                        'evidence_level':level,'sample_origin':'NO_SAMPLES'},'evidence':proof})
                self.db.execute('INSERT INTO hw_objects VALUES(?,?,?,?)',(n['id'],project_id,kind,key))
                return n['id']

            def edge(a,b,kind,proof):
                self.topology._write_relationship({'source_id':a,'target_id':b,'relation_type':kind,
                    'confirmation_status':'unconfirmed','evidence':proof,
                    'metadata':{'logical_only':True,'physical_link_verified':False,'engineering_project_id':project_id}})

            proof=[{'file':'catalog.json','sha256':parsed['canonical_sha256'],'method':'CANONICAL_CATALOG'}]
            source_node=node('source','source',parsed['source_key'],proof)
            device_id=stable_id('HWD',project_id,'logical-point-container')
            self.store.save_device({'id':device_id,'name':'工程逻辑点容器 · '+parsed['source_key'][:150],
                'enabled':False,'metadata':{'logical_only':True,'physical_identity_status':'UNVERIFIED','h2_project':project_id}})
            source_id=stable_id('HWS',project_id)
            self.store.save_source({'id':source_id,'device_id':device_id,'driver_id':'csv','enabled':False,'authorized':False,
                'config':{'offline_engineering':True,'honeywell_h2':True,'project_id':project_id}})
            group=node('group','logical-point-container','工程逻辑点（非物理设备）',proof,device_id)
            edge(source_node,group,'contains',proof)
            controllers, channels = {}, {}
            for c in parsed['controllers']:
                channel_key=json_text([c.get('point_server_alias'),c.get('cbus_number')])
                if channel_key not in channels:
                    channels[channel_key]=node('channel',channel_key,'C-Bus 配置 '+str(c.get('cbus_number')),c['evidence'],level='CONTROLLER_LINK_FOUND')
                    edge(source_node,channels[channel_key],'contains',c['evidence'])
                controllers[c['name']]=node('controller',c['native_id'],c['name'],c['evidence'],level='CONTROLLER_LINK_FOUND')
                edge(channels[channel_key],controllers[c['name']],'contains',c['evidence'])
            definitions={d['name']:d for d in parsed['definitions']}
            refs={}
            for display in parsed['displays']:
                for binding in display['bindings']:
                    refs.setdefault(binding['logical_name'],binding['evidence'])
            point_ids={}
            for name in sorted(set(definitions)|set(refs)):
                definition=definitions.get(name)
                proof=definition['evidence'] if definition else refs[name]
                level='CONTROLLER_LINK_FOUND' if definition and definition.get('controller_ref') in controllers else ('POINT_DEFINITION_FOUND' if definition else 'POINT_REFERENCE_FOUND')
                native='qdb:'+definition['native_id'] if definition else 'dsp:'+name
                point_id=stable_id('HPT',project_id,native)
                mapping={'mapping_id':stable_id('HMAP',project_id,native),'native_tag':name,
                    'native_address':None,'user_address_raw':definition.get('user_address') if definition else None,
                    'raw_type':definition.get('item_type') if definition else 'UNVERIFIED',
                    'type_decode_status':'UNVERIFIED','unit_status':'UNVERIFIED','semantic_status':'UNVERIFIED',
                    'physical_signal_role':'UNVERIFIED','physical_identity_status':'UNVERIFIED',
                    'evidence_level':level,'source_evidence':proof,'definition':definition,
                    'read_only':True,'offline_engineering':True,'honeywell_h2':True,'sample_origin':'NO_SAMPLES',
                    'project_id':project_id,'source_version':parsed['source_version']}
                self.store.save_point({'id':point_id,'device_id':device_id,'source_id':source_id,'name':name,
                    'quantity':'unknown','unit':'','mapping':mapping,'enabled':False})
                self.db.execute('INSERT INTO hw_points VALUES(?,?,?,?)',(point_id,project_id,name,json_text(definition)))
                pnode=node('point',native,name,proof,point=point_id,level=level)
                edge(group,pnode,'has_point',proof)
                if definition and definition.get('controller_ref') in controllers:
                    edge(controllers[definition['controller_ref']],pnode,'has_point',proof)
                point_ids[name]=(point_id,pnode)
            for display in parsed['displays']:
                file=display['file']; name=file.rsplit('/',1)[-1]
                proof=[{'file':file,'sha256':display['sha256'],'method':'SOURCE_FILE','byte_offset':0}]
                candidate=None
                if re.match(r'^\d{3}-',name):
                    candidate=stable_id('HWD',project_id,'display:'+file)
                    self.store.save_device({'id':candidate,'name':name,'enabled':False,
                        'metadata':{'candidate_kind':'DISPLAY_FILENAME_ONLY','source_evidence':proof,
                            'logical_only':True,'physical_identity_status':'UNVERIFIED','h2_project':project_id}})
                dn=node('display',file,name,proof,device=candidate)
                edge(source_node,dn,'contains',proof)
                for binding in display['bindings']:
                    pid,pn=point_ids[binding['logical_name']]
                    bid=stable_id('HBL',project_id,file,json_text(binding))
                    self.db.execute('INSERT INTO hw_bindings VALUES(?,?,?,?,?,?,?,?)',
                                    (bid,project_id,dn,pid,json_text(binding),'UNVERIFIED','[]',''))
                    edge(dn,pn,'has_point',binding['evidence'])
            self.store._audit('honeywell_h2_commit','project',project_id,parsed['statistics'])
        return {'project_id':project_id,'already_committed':False,'points_added':len(point_ids),'statistics':parsed['statistics']}

    def tree(self, project_id):
        project=self.project(project_id)
        rows=self.db.execute('SELECT n.*,o.kind AS engineering_kind FROM hw_objects o JOIN topology_nodes n ON n.id=o.id WHERE o.project_id=? ORDER BY o.kind,n.name',(project_id,))
        nodes=[self.topology._decode_node(r) for r in rows]
        ids={n['id'] for n in nodes}
        payload=json.loads(self.db.execute('SELECT payload FROM hw_projects WHERE id=?',(project_id,)).fetchone()[0])
        return {'project':project,'nodes':nodes,'relationships':[r for r in self.topology.relationships() if r['source_id'] in ids and r['target_id'] in ids],
                'displays':payload['displays'],'controllers':payload['controllers'],'samples':0,'physical_identity_status':'UNVERIFIED'}

    def points(self, project_id, display_id=None):
        self.project(project_id)
        sql='SELECT * FROM hw_points WHERE project_id=?'; args=[project_id]
        if display_id:
            obj=self.db.execute('SELECT kind FROM hw_objects WHERE project_id=? AND id=?',(project_id,display_id)).fetchone()
            if obj is None:
                raise KeyError(display_id)
            if obj['kind']=='display':
                sql+=' AND point_id IN (SELECT point_id FROM hw_bindings WHERE project_id=? AND display_id=?)'
                args.extend([project_id,display_id])
            elif obj['kind']=='controller':
                sql+=' AND point_id IN (SELECT n.point_id FROM topology_relationships r JOIN topology_nodes n ON n.id=r.target_id WHERE r.source_id=? AND r.relation_type=\'has_point\')'
                args.append(display_id)
            else:
                raise ValueError('请选择画面候选或控制器配置')
        result=[]
        for row in self.db.execute(sql+' ORDER BY logical_name',args):
            point=self.store.point(row['point_id']); mapping=point['mapping']
            result.append({'point_id':point['id'],'mapping_id':mapping['mapping_id'],'logical_name':row['logical_name'],
                           'evidence_level':mapping['evidence_level'],'raw_type':mapping['raw_type'],
                           'value':None,'sample_origin':'NO_SAMPLES','unit_status':'UNVERIFIED'})
        return result

    def point(self, project_id, point_id):
        self.project(project_id)
        if not self.db.execute('SELECT 1 FROM hw_points WHERE project_id=? AND point_id=?',(project_id,point_id)).fetchone():
            raise KeyError(point_id)
        return {'point':self.store.point(point_id),'value':None,'latest':None,'sample_origin':'NO_SAMPLES',
                'bindings':[dict(r,raw_binding=json.loads(r['raw_binding']),review_evidence=json.loads(r['review_evidence']))
                            for r in self.db.execute('SELECT * FROM hw_bindings WHERE project_id=? AND point_id=?',(project_id,point_id))]}

    def review_link(self, project_id, body):
        isolated_path(self.store.path); self.project(project_id)
        reviewer=required_text(body.get('reviewer'),'审核人',maximum=200)
        status=body.get('status'); proof=body.get('evidence')
        if status not in ('REVIEWED','REJECTED') or not isinstance(proof,list) or not proof:
            raise ValueError('仅允许审核或拒绝静态引用，需要依据')
        reject_secrets(proof)
        with self.store.transaction():
            changed=self.db.execute('UPDATE hw_bindings SET review_status=?,review_evidence=?,reviewer=? WHERE id=? AND project_id=?',
                                   (status,json_text(proof),reviewer,body.get('binding_id'),project_id)).rowcount
            if changed != 1:
                raise KeyError(body.get('binding_id'))
            self.store._audit('review_honeywell_static_link','binding',body['binding_id'],body)
        return {'status':status,'physical_identity_status':'UNVERIFIED'}
