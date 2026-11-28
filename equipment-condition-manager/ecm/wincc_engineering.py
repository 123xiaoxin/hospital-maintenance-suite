"""Evidence-backed offline engineering assets. No transport or executable scripts."""
import csv
import hashlib
import io
import json
from decimal import Decimal, InvalidOperation

from .storage import json_text, reject_secrets, required_text, utc_now
from .topology import Topology, stable_id
from .semantics import Semantics, point_contract
from .wincc_types import normalize_wincc_type

MAX_BYTES = 10_000_000
NESTED = {'supplemental_opf_evidence', 'possible_opf_counterpart_unverified',
          'linear_scaling', 'other_parameters_raw', 'business_names', 'archive_records',
          'pdl_bindings', 'field_differences', 'source_evidence', 'mdf_string_evidence',
          'independent_mdf_direct_probe'}
NULLABLE = {'native_tag_name', 'documented_kepware_enum_candidate', 'engineering_unit'}
INTEGERS = {'requested_opc_type_code_raw', 'opf_native_type_code_raw'}
REQUIRED = {'mapping_id', 'wincc_variable_name', 'wincc_group', 'connection',
            'opc_item_id_raw', 'kepware_channel_configuration_name',
            'kepware_device_configuration_name', 'wincc_data_type_raw',
            'requested_opc_type_code_raw', 'format_adjustment_raw', 'linear_scaling',
            'business_names', 'archive_records', 'source_evidence', 'field_differences',
            'semantic_status', 'physical_signal_role', 'unit_status', 'engineering_unit',
            'mapping_validation_status', 'pdl_bindings'}

SCHEMA = '''
CREATE TABLE IF NOT EXISTS wincc_projects(
 id TEXT PRIMARY KEY, source_key TEXT NOT NULL UNIQUE, canonical_sha256 TEXT NOT NULL,
 upload_sha256 TEXT NOT NULL, file_name TEXT NOT NULL, stats TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN('COMMITTED','ROLLED_BACK')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wincc_objects(
 id TEXT PRIMARY KEY REFERENCES topology_nodes(id), project_id TEXT NOT NULL REFERENCES wincc_projects(id),
 kind TEXT NOT NULL, native_key TEXT NOT NULL, UNIQUE(project_id,kind,native_key));
CREATE TABLE IF NOT EXISTS wincc_variables(
 project_id TEXT NOT NULL REFERENCES wincc_projects(id), mapping_id TEXT NOT NULL,
 point_id TEXT NOT NULL UNIQUE REFERENCES measurement_points(id),
 group_id TEXT NOT NULL REFERENCES wincc_objects(id), raw_row TEXT NOT NULL, type_config TEXT NOT NULL,
 PRIMARY KEY(project_id,mapping_id));
CREATE TABLE IF NOT EXISTS wincc_business_links(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES wincc_projects(id),
 business_id TEXT NOT NULL REFERENCES wincc_objects(id),
 point_id TEXT NOT NULL REFERENCES measurement_points(id),
 basis TEXT NOT NULL, status TEXT NOT NULL, evidence TEXT NOT NULL,
 reviewer TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(project_id,business_id,point_id));
'''


def _reject_constant(value):
    raise ValueError('JSON 不允许非有限数字：'+value)


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('JSON 字段重复：'+key)
        value[key] = item
    return value


def load_json(text):
    return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)


def parse_mapping(config):
    """Pure parsing of uploaded unified mappings; source paths are inert evidence."""
    if not isinstance(config, dict):
        raise ValueError('导入配置必须为对象')
    if any(k in config for k in ('path', 'url', 'endpoint', 'file_path', 'samples')):
        raise ValueError('仅接受离线配置正文，不读取路径、端点或采样')
    namespace = required_text(config.get('source_key', ''), '稳定来源标识', maximum=200)
    content = config.get('content')
    if not isinstance(content, str) or not 0 < len(content.encode('utf-8')) <= MAX_BYTES:
        raise ValueError('正文为空或超过 10 MB')
    upload_hash = hashlib.sha256(content.encode('utf-8')).hexdigest()
    format = config.get('format', 'json')
    if format == 'json':
        rows = load_json(content.lstrip('\ufeff'))
    elif format == 'csv':
        reader = csv.DictReader(io.StringIO(content.lstrip('\ufeff'), newline=''), strict=True)
        columns = reader.fieldnames or []
        if not columns or len(columns) != len(set(columns)) or any(not c for c in columns):
            raise ValueError('CSV 表头为空或重复')
        rows = []
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError('CSV 列数不一致')
            for field in NESTED:
                if field in row:
                    row[field] = load_json(row[field]) if row[field] else None
            for field in INTEGERS:
                if field in row:
                    row[field] = int(row[field]) if row[field] else None
            for field in NULLABLE:
                if field in row and row[field] == '':
                    row[field] = None
            rows.append(row)
            if len(rows) > 10_000:
                raise ValueError('最多 10000 条变量')
    else:
        raise ValueError('只支持 unified-mapping JSON 或 CSV')
    if not isinstance(rows, list) or not 0 < len(rows) <= 10_000:
        raise ValueError('需要有限的非空变量列表')
    mapping_ids, native_ids, groups, type_configs, warnings = set(), set(), set(), {}, []
    archive_count = 0
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or REQUIRED - row.keys():
            raise ValueError(f'第{index}条缺少统一映射必需字段')
        reject_secrets(row)
        for field in ('mapping_id', 'wincc_variable_name', 'wincc_group', 'connection',
                      'opc_item_id_raw', 'wincc_data_type_raw'):
            required_text(row[field], field, maximum=500)
        if row['mapping_id'] in mapping_ids:
            raise ValueError('mapping_id 重复，不自动合并')
        identity = row['connection'], row['wincc_variable_name']
        if identity in native_ids:
            raise ValueError('同一连接中的原变量身份重复')
        mapping_ids.add(row['mapping_id'])
        native_ids.add(identity)
        groups.add((row['connection'], row['wincc_group']))
        if row['semantic_status'] != 'UNVERIFIED' or row['physical_signal_role'] != 'UNVERIFIED' or row['unit_status'] != 'UNVERIFIED' or row['engineering_unit'] not in (None, ''):
            raise ValueError('离线配置不可自动提升语义、单位或物理角色验证状态')
        for field in ('source_evidence', 'business_names', 'archive_records', 'field_differences', 'pdl_bindings'):
            if not isinstance(row[field], list):
                raise ValueError(field+'必须为列表')
        if not row['source_evidence'] or any(not isinstance(e, dict) or not e.get('file') or not e.get('file_sha256') for e in row['source_evidence']):
            raise ValueError('源证据需要原始文件及 SHA256')
        if any(not isinstance(n, str) or not n for n in row['business_names']):
            raise ValueError('归档业务名称必须保留原始非空文本')
        for archive in row['archive_records']:
            if not isinstance(archive, dict) or archive.get('values', {}).get('PROCVARNAME') != row['wincc_variable_name'] or not archive.get('evidence'):
                raise ValueError('归档名称必须按原变量名精确关联并带证据')
        names = [a['values'].get('VARNAME') for a in row['archive_records']]
        if sorted(names) != sorted(row['business_names']):
            raise ValueError('归档业务名称与原记录不一致')
        archive_count += len(names)
        scale = row['linear_scaling']
        if not isinstance(scale, dict) or type(scale.get('enabled')) is not bool:
            raise ValueError('标定需保留明确 enabled 状态及原始参数')
        if scale['enabled']:
            try:
                values = [Decimal(scale[k]) for k in ('as_from_raw', 'as_to_raw', 'os_from_raw', 'os_to_raw')]
                if not all(v.is_finite() for v in values) or values[0] == values[1]:
                    raise ValueError('标定范围无效')
                coefficient = (values[3]-values[2])/(values[1]-values[0])
                offset = values[2]-coefficient*values[0]
                if Decimal(scale['coefficient']) != coefficient or Decimal(scale['offset']) != offset:
                    raise ValueError('标定参数与系数不一致')
            except (InvalidOperation, TypeError, KeyError):
                raise ValueError('标定参数无法核对') from None
        opc = row['requested_opc_type_code_raw']
        if type(opc) is not int:
            raise ValueError('OPC 请求类型需保留整数原码')
        typ = normalize_wincc_type(row['wincc_data_type_raw'], opc, row['format_adjustment_raw'], scale)
        type_configs[row['mapping_id']] = typ
        if typ['ecm_type'] == 'unknown':
            warnings.append({'code': 'UNKNOWN_DATA_TYPE', 'mapping_id': row['mapping_id'], 'raw_type': row['wincc_data_type_raw']})
    canonical = json_text(sorted(rows, key=lambda row: row['mapping_id']))
    return {'source_key': namespace, 'rows': rows, 'type_configs': type_configs,
            'canonical_sha256': hashlib.sha256(canonical.encode('utf-8')).hexdigest(),
            'upload_sha256': upload_hash, 'file_name': required_text(config.get('file_name', ''), '文件名', False, 500),
            'statistics': {'variables': len(rows), 'unique_mapping_ids': len(mapping_ids),
                           'groups': len(groups), 'archive_names': archive_count,
                           'rtu_differences': sum(bool(r.get('supplemental_opf_evidence') and r['field_differences']) for r in rows),
                           'scaling_enabled': sum(r['linear_scaling']['enabled'] for r in rows), 'samples': 0},
            'warnings': warnings, 'semantic_status': 'UNVERIFIED', 'physical_identity_status': 'UNVERIFIED'}


class Engineering:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.topology = Topology(store)

    def exists(self):
        return bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wincc_projects'").fetchone())

    def projects(self):
        if not self.exists():
            return []
        return [dict(r, statistics=json.loads(r['stats'])) for r in self.db.execute('SELECT * FROM wincc_projects ORDER BY created_at DESC')]

    def project(self, identifier):
        return next((p for p in self.projects() if p['id'] == identifier), None) or self._missing(identifier)

    @staticmethod
    def _missing(identifier):
        raise KeyError(identifier)

    def commit(self, parsed, confirm):
        if confirm is not True:
            raise ValueError('请明确确认只提交离线工程配置')
        namespace = 'wincc-engineering:'+parsed['source_key']
        project_id = stable_id('WCP', namespace)
        with self.store.transaction():
            for statement in SCHEMA.split(';'):
                if statement.strip():
                    self.db.execute(statement)
            old = self.db.execute('SELECT * FROM wincc_projects WHERE id=?', (project_id,)).fetchone()
            if old and old['canonical_sha256'] != parsed['canonical_sha256']:
                raise ValueError('来源已存在不同配置；保留旧档案，请使用独立来源版本并人工审核')
            if old and old['status'] == 'COMMITTED':
                return {'project_id': project_id, 'already_committed': True, 'points_added': 0, 'statistics': parsed['statistics']}
            stamp = utc_now()
            self.db.execute('INSERT INTO wincc_projects VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,updated_at=excluded.updated_at',
                (project_id, namespace, parsed['canonical_sha256'], parsed['upload_sha256'], parsed['file_name'],
                 json_text(parsed['statistics']), 'COMMITTED', stamp, stamp))

            def node(kind, key, name, evidence, device_id=None, point_id=None):
                native = json_text(key)
                identity = 'engineering:'+kind+':'+hashlib.sha256(native.encode()).hexdigest()
                actual_kind = {'source': 'gateway', 'group': 'equipment', 'business': 'equipment'}.get(kind, kind)
                value = self.topology._write_node({'source_key': namespace, 'external_id': identity,
                    'kind': actual_kind, 'name': name, 'mode': 'offline', 'identification_status': 'identified',
                    'confirmed': False, 'device_id': device_id, 'point_id': point_id,
                    'metadata': {'engineering_project_id': project_id, 'engineering_kind': kind,
                                 'logical_only': True, 'physical_identity_verified': False,
                                 'verification_status': 'UNVERIFIED', 'offline': True}, 'evidence': evidence})
                self.db.execute('INSERT OR IGNORE INTO wincc_objects VALUES(?,?,?,?)', (value['id'], project_id, kind, native))
                return value['id']

            def edge(source, target, relation, evidence):
                self.topology._write_relationship({'source_id': source, 'target_id': target,
                    'relation_type': relation, 'confirmation_status': 'unconfirmed',
                    'evidence': evidence, 'metadata': {'logical_only': True, 'physical_link_verified': False,
                    'engineering_project_id': project_id}})

            source_node = node('source', [project_id], parsed['source_key'],
                               [{'kind': 'uploaded_unified_mapping', 'sha256': parsed['upload_sha256'], 'file': parsed['file_name']}])
            groups, channels, controllers, businesses = {}, {}, {}, {}
            for row in parsed['rows']:
                proof = row['source_evidence']
                channel = row['kepware_channel_configuration_name']
                controller = row['kepware_device_configuration_name']
                group_key = row['connection'], row['wincc_group']
                if group_key not in groups:
                    identity = stable_id('WCG', project_id, *group_key)
                    device_id, source_id = stable_id('MON', identity), stable_id('SRC', identity)
                    self.store.save_device({'id': device_id, 'name': row['wincc_group'], 'enabled': False,
                        'metadata': {'engineering_project_id': project_id, 'logical_only': True,
                                     'physical_identity_status': 'UNVERIFIED', 'connection': row['connection']}})
                    self.store.save_source({'id': source_id, 'device_id': device_id, 'driver_id': 'csv',
                        'enabled': False, 'authorized': False,
                        'config': {'offline': True, 'offline_engineering': True, 'engineering_project_id': project_id}})
                    group_node = node('group', list(group_key), row['wincc_group'], proof, device_id=device_id)
                    groups[group_key] = group_node, device_id, source_id
                group_node, device_id, source_id = groups[group_key]
                if channel and controller:
                    if channel not in channels:
                        channels[channel] = node('channel', [channel], channel, proof)
                        edge(source_node, channels[channel], 'contains', proof)
                    controller_key = channel, controller
                    if controller_key not in controllers:
                        controllers[controller_key] = node('controller', list(controller_key), controller, proof)
                        edge(channels[channel], controllers[controller_key], 'contains', proof)
                    edge(controllers[controller_key], group_node, 'contains', proof)
                else:
                    edge(source_node, group_node, 'contains', proof)
                point_id = stable_id('PT', project_id, row['mapping_id'])
                type_config = parsed['type_configs'][row['mapping_id']]
                mapping = {'mapping_id': row['mapping_id'], 'native_tag': row['wincc_variable_name'],
                    'native_address': row.get('plc_or_modbus_address', ''), 'full_item_id': row['opc_item_id_raw'],
                    'raw_type': row['wincc_data_type_raw'], 'type_conversion': type_config,
                    'format_adjustment_raw': row['format_adjustment_raw'], 'linear_scaling': row['linear_scaling'],
                    'business_names': row['business_names'], 'semantic_status': 'UNVERIFIED',
                    'unit_status': 'UNVERIFIED', 'physical_signal_role': 'UNVERIFIED',
                    'read_only': True, 'engineering_project_id': project_id, 'offline_engineering': True,
                    'source_evidence': proof, 'mapping_validation_status': row['mapping_validation_status'],
                    'field_differences': row['field_differences'], 'source_project': row.get('source_project'),
                    'project_version': row.get('project_version'), 'sample_origin': 'NO_SAMPLES'}
                self.store.save_point({'id': point_id, 'device_id': device_id, 'source_id': source_id,
                    'name': row['wincc_variable_name'], 'quantity': 'unknown', 'unit': '', 'mapping': mapping, 'enabled': False})
                Semantics(self.store).record(self.store.point(point_id))
                point_node = node('point', [row['mapping_id']], row['wincc_variable_name'], proof, point_id=point_id)
                edge(group_node, point_node, 'has_point', proof)
                if channel and controller:
                    edge(controllers[(channel, controller)], point_node, 'has_point', proof)
                self.db.execute('INSERT INTO wincc_variables VALUES(?,?,?,?,?,?)',
                    (project_id, row['mapping_id'], point_id, group_node, json_text(row), json_text(type_config)))
                for archive in row['archive_records']:
                    raw_name = archive['values']['VARNAME']
                    # A suffix is a BUSINESS LABEL from an explicit archive name,
                    # never evidence that two configuration objects are one PLC.
                    label = raw_name.rsplit('_', 1)[1] if '_' in raw_name else '业务归属待审 · '+row['wincc_group']
                    business_key = [row['connection'], label] if '_' in raw_name else list(group_key)+['UNVERIFIED']
                    key = json_text(business_key)
                    archive_proof = [archive['evidence']]
                    if key not in businesses:
                        businesses[key] = node('business', business_key, label, archive_proof)
                    business = businesses[key]
                    edge(group_node, business, 'contains', archive_proof)
                    edge(business, point_node, 'has_point', archive_proof)
                    self.db.execute('INSERT OR IGNORE INTO wincc_business_links VALUES(?,?,?,?,?,?,?,?,?)',
                        (stable_id('WBL', project_id, business, point_id), project_id, business, point_id,
                         'ARCHIVE_NAME_LABEL_NOT_PHYSICAL_IDENTITY', 'UNVERIFIED', json_text(archive_proof), '', stamp))
            self.store._audit('commit_wincc_engineering', 'wincc_project', project_id, parsed['statistics'])
        return {'project_id': project_id, 'already_committed': False, 'points_added': len(parsed['rows']), 'statistics': parsed['statistics']}

    def tree(self, project_id):
        project = self.project(project_id)
        rows = self.db.execute('SELECT o.kind AS engineering_kind,n.* FROM wincc_objects o JOIN topology_nodes n ON n.id=o.id WHERE o.project_id=? ORDER BY o.kind,n.name,n.id', (project_id,))
        nodes = [dict(self.topology._decode_node(r), engineering_kind=r['engineering_kind']) for r in rows]
        ids = {n['id'] for n in nodes}
        relationships = [r for r in self.topology.relationships() if r['source_id'] in ids and r['target_id'] in ids]
        rejected = {(r['business_id'], r['point_id']) for r in self.db.execute("SELECT business_id,point_id FROM wincc_business_links WHERE project_id=? AND status='REJECTED'", (project_id,))}
        point_ids = {n['id']: n['point_id'] for n in nodes}
        relationships = [r for r in relationships if (r['source_id'], point_ids[r['target_id']]) not in rejected]
        return {'project': project, 'nodes': nodes, 'relationships': relationships,
                'roots': [n['id'] for n in nodes if n['engineering_kind'] == 'source'],
                'samples': self.db.execute('SELECT COUNT(*) FROM readings r JOIN wincc_variables v ON v.point_id=r.point_id WHERE v.project_id=?',(project_id,)).fetchone()[0],
                'physical_identity_status': 'UNVERIFIED'}

    def variables(self, project_id, object_id=None, runtime_status=None):
        self.project(project_id)
        args = [project_id]
        sql = 'SELECT v.* FROM wincc_variables v WHERE v.project_id=?'
        if object_id:
            obj = self.db.execute('SELECT kind FROM wincc_objects WHERE project_id=? AND id=?', (project_id, object_id)).fetchone()
            if obj is None:
                raise KeyError(object_id)
            if obj['kind'] == 'group':
                sql += ' AND v.group_id=?'
                args.append(object_id)
            elif obj['kind'] == 'business':
                sql += " AND v.point_id IN (SELECT point_id FROM wincc_business_links WHERE project_id=? AND business_id=? AND status<>'REJECTED')"
                args += [project_id, object_id]
            elif obj['kind'] == 'point':
                sql += ' AND v.point_id=(SELECT point_id FROM topology_nodes WHERE id=?)'
                args.append(object_id)
            elif obj['kind'] in ('controller', 'channel'):
                # Explicit configuration fields, not a guessed name/number join.
                node = self.topology.node(object_id)
                native = json.loads(self.db.execute('SELECT native_key FROM wincc_objects WHERE id=?', (object_id,)).fetchone()[0])
                sql += ' AND json_extract(v.raw_row,\'$.kepware_channel_configuration_name\')=?'
                args.append(native[0])
                if obj['kind'] == 'controller':
                    sql += ' AND json_extract(v.raw_row,\'$.kepware_device_configuration_name\')=?'
                    args.append(native[1])
        result = []
        for r in self.db.execute(sql+' ORDER BY v.mapping_id', args):
            raw = json.loads(r['raw_row'])
            point = point_contract(self.store.point(r['point_id']))
            live=None
            count=self.db.execute('SELECT COUNT(*) FROM readings WHERE point_id=?',(r['point_id'],)).fetchone()[0]
            if point['mapping'].get('v03_lab_binding'):
                from .opc.persistence import current
                live=current(self.store,r['point_id'],runtime=runtime_status or {'state':'STOPPED'})
            result.append({'mapping_id': r['mapping_id'], 'point_id': r['point_id'], 'group_id': r['group_id'],
                'variable_name': raw['wincc_variable_name'], 'group': raw['wincc_group'],
                'business_names': raw['business_names'], 'full_opc_item': raw['opc_item_id_raw'],
                'native_address': raw.get('plc_or_modbus_address'), 'raw_type': raw['wincc_data_type_raw'],
                'type_config': json.loads(r['type_config']), 'validation_status': raw['mapping_validation_status'],
                'semantic_status': point['semantic_status'], 'unit_status': 'UNVERIFIED',
                'physical_role_status': 'UNVERIFIED', 'value':live['value'] if live else None,
                'live_status':live,'sample_origin':'SIMULATED' if live else 'NO_SAMPLES','sample_count':count})
        return result

    def variable(self, project_id, mapping_id):
        self.project(project_id)
        row = self.db.execute('SELECT * FROM wincc_variables WHERE project_id=? AND mapping_id=?', (project_id, mapping_id)).fetchone()
        if row is None:
            raise KeyError(mapping_id)
        return {'mapping_id': mapping_id, 'point': point_contract(self.store.point(row['point_id'])),
                'raw_mapping': json.loads(row['raw_row']), 'type_config': json.loads(row['type_config']),
                'latest': self.store.latest(row['point_id']),
                'business_links': [dict(r, evidence=json.loads(r['evidence'])) for r in self.db.execute('SELECT * FROM wincc_business_links WHERE point_id=?', (row['point_id'],))]}

    def review_link(self, project_id, body):
        if self.project(project_id)['status'] != 'COMMITTED':
            raise ValueError('工程已撤回')
        reviewer = required_text(body.get('reviewer', ''), '审核人', maximum=200)
        evidence = body.get('evidence')
        if not isinstance(evidence, list) or not evidence or any(not isinstance(e, (dict, str)) or not e for e in evidence):
            raise ValueError('需要非空人工审核证据')
        reject_secrets(evidence)
        status = body.get('status')
        if status not in ('REVIEWED', 'REJECTED'):
            raise ValueError('只能审核名称关联，不可提升为现场 VERIFIED')
        business, point = body.get('business_id'), body.get('point_id')
        if not self.db.execute("SELECT 1 FROM wincc_objects WHERE project_id=? AND id=? AND kind='business'", (project_id, business)).fetchone() or not self.db.execute('SELECT 1 FROM wincc_variables WHERE project_id=? AND point_id=?', (project_id, point)).fetchone():
            raise ValueError('关联对象必须属于同一工程的业务候选和测点')
        identifier = stable_id('WBL', project_id, business, point)
        with self.store.transaction():
            self.db.execute('INSERT INTO wincc_business_links VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,evidence=excluded.evidence,reviewer=excluded.reviewer,updated_at=excluded.updated_at',
                (identifier, project_id, business, point, 'MANUAL_NAME_ASSOCIATION_NOT_PHYSICAL_IDENTITY', status, json_text(evidence), reviewer, utc_now()))
            point_node = self.db.execute('SELECT id FROM topology_nodes WHERE point_id=?', (point,)).fetchone()[0]
            self.topology._write_relationship({'source_id': business, 'target_id': point_node,
                'relation_type': 'has_point', 'confirmation_status': 'unconfirmed', 'evidence': evidence,
                'metadata': {'logical_only': True, 'physical_link_verified': False,
                             'engineering_project_id': project_id, 'name_review_status': status}})
            self.store._audit('review_wincc_name_link', 'wincc_business_link', identifier, body)
        return {'id': identifier, 'status': status, 'physical_identity_status': 'UNVERIFIED'}

    def rollback(self, project_id, confirm):
        if confirm is not True:
            raise ValueError('撤回需要明确确认')
        with self.store.transaction():
            project = self.project(project_id)
            if project['status'] == 'ROLLED_BACK':
                return {'project_id': project_id, 'already_rolled_back': True}
            owned = [dict(r) for r in self.db.execute('SELECT n.* FROM wincc_objects o JOIN topology_nodes n ON n.id=o.id WHERE o.project_id=?', (project_id,))]
            ids = {n['id'] for n in owned}
            devices = {n['device_id'] for n in owned if n['device_id']}
            points = {n['point_id'] for n in owned if n['point_id']}
            if any((r['source_id'] in ids) != (r['target_id'] in ids) for r in self.topology.relationships()):
                raise ValueError('存在跨工程关系，不能自动撤回')
            for identifier in devices:
                if self.db.execute('SELECT 1 FROM readings WHERE device_id=?', (identifier,)).fetchone() or self.db.execute('SELECT 1 FROM observations WHERE device_id=?', (identifier,)).fetchone() or self.db.execute('SELECT 1 FROM external_asset_links WHERE device_id=?', (identifier,)).fetchone() or self.db.execute('SELECT 1 FROM validation_records WHERE device_id=?', (identifier,)).fetchone():
                    raise ValueError('已有采样、观察或外部关联，禁止删除档案')
                if any(p['id'] not in points or p['mapping_version'] != 1 for p in self.store.points(identifier)):
                    raise ValueError('存在新增测点或人工语义版本，禁止自动撤回')
                if any(not s['config'].get('offline_engineering') or s['config'].get('engineering_project_id') != project_id for s in self.store.sources(identifier)):
                    raise ValueError('存在其他数据源，禁止自动撤回')
            self.db.execute('DELETE FROM wincc_business_links WHERE project_id=?', (project_id,))
            self.db.execute('DELETE FROM wincc_variables WHERE project_id=?', (project_id,))
            self.db.execute('DELETE FROM wincc_objects WHERE project_id=?', (project_id,))
            for identifier in ids:
                self.db.execute('DELETE FROM topology_relationships WHERE source_id=? OR target_id=?', (identifier, identifier))
            for identifier in ids:
                self.db.execute('DELETE FROM topology_nodes WHERE id=?', (identifier,))
            for identifier in points:
                self.db.execute('DELETE FROM point_semantics WHERE point_id=?', (identifier,))
                self.db.execute('DELETE FROM point_mappings WHERE point_id=?', (identifier,))
                self.db.execute('DELETE FROM measurement_points WHERE id=?', (identifier,))
            for identifier in devices:
                self.db.execute('DELETE FROM data_sources WHERE device_id=?', (identifier,))
                self.db.execute('DELETE FROM monitoring_devices WHERE id=?', (identifier,))
            self.db.execute("UPDATE wincc_projects SET status='ROLLED_BACK',updated_at=? WHERE id=?", (utc_now(), project_id))
            result = {'project_id': project_id, 'points_removed': len(points), 'groups_removed': len(devices)}
            self.store._audit('rollback_wincc_engineering', 'wincc_project', project_id, result)
            return result
