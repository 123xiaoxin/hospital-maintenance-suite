"""Evidence-backed topology and atomic discovery adoption over the v1 Store."""
import hashlib
import json
import math
from uuid import uuid4

from .storage import boolean, json_text, normalize_time, reject_secrets, required_text, utc_now

KINDS = ('interface', 'gateway', 'channel', 'controller', 'equipment', 'point')
MODES = ('simulation', 'offline', 'known_protocol', 'registered')
RELATIONS = ('connected_to', 'contains', 'controls', 'has_point')
CONFIRMATIONS = ('unconfirmed', 'confirmed', 'unknown')
HIERARCHY = ('connected_to', 'contains')


def stable_id(prefix, *identity):
    """An explicit namespace and external identity, never a mutable display name."""
    encoded = json_text(list(identity)).encode('utf-8')
    return prefix + '-' + hashlib.sha256(encoded).hexdigest()[:24]


def evidence_list(value, required=False):
    if not isinstance(value, list) or len(value) > 1000:
        raise ValueError('识别依据必须是证据列表')
    if any(not isinstance(item, (str, dict)) or not item for item in value):
        raise ValueError('证据必须是非空文字或对象')
    if required and not value:
        raise ValueError('关系必须包含证据来源')
    reject_secrets(value)
    json_text(value)
    return value


class Topology:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    @staticmethod
    def _decode_node(row):
        if row is None:
            return None
        result = dict(row)
        result['metadata'] = json.loads(result['metadata'])
        result['evidence'] = json.loads(result['evidence'])
        result['confirmed'] = bool(result['confirmed'])
        result['registered'] = bool(result['device_id'] or result['point_id'])
        result['discovered'] = result['mode'] != 'registered'
        result['user_address'] = result['metadata'].get('user_address', '')
        result['object_type'] = result['metadata'].get('object_type', '')
        return result

    @staticmethod
    def _decode_relationship(row):
        result = dict(row)
        result['evidence'] = json.loads(result['evidence'])
        result['metadata'] = json.loads(result['metadata'])
        return result

    def nodes(self, kind=None):
        if kind is not None and kind not in KINDS:
            raise ValueError('拓扑对象类型无效')
        query, args = ('SELECT * FROM topology_nodes WHERE kind=? ORDER BY source_key,kind,name,id', (kind,)) if kind else ('SELECT * FROM topology_nodes ORDER BY source_key,kind,name,id', ())
        return [self._decode_node(row) for row in self.db.execute(query, args)]

    def node(self, identifier):
        row = self.db.execute('SELECT * FROM topology_nodes WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise KeyError(identifier)
        return self._decode_node(row)

    def save_node(self, body):
        with self.store.transaction():
            result = self._write_node(body)
            self.store._audit('save', 'topology_node', result['id'], body)
            return result

    def _write_node(self, body):
        if not isinstance(body, dict):
            raise ValueError('拓扑对象必须是对象')
        old = self.node(body['id']) if body.get('id') and self.db.execute('SELECT 1 FROM topology_nodes WHERE id=?', (body['id'],)).fetchone() else None
        incoming = dict(old or {}, **body)
        namespace = required_text(incoming.get('source_key', 'manual'), '来源命名空间', maximum=500)
        external = required_text(incoming.get('external_id', ''), '外部稳定 ID', maximum=500)
        identifier = required_text(incoming.get('id') or stable_id('NODE', namespace, external), '拓扑 ID', maximum=200)
        matching = self.db.execute('SELECT * FROM topology_nodes WHERE source_key=? AND external_id=?', (namespace, external)).fetchone()
        if matching:
            if body.get('id') and matching['id'] != identifier:
                raise ValueError('此来源的外部身份已绑定另一拓扑对象')
            identifier = matching['id']
            if old is None:
                old = self._decode_node(matching)
                incoming = dict(old, **body)
        if old and (old['source_key'] != namespace or old['external_id'] != external):
            raise ValueError('拓扑来源及外部身份不可修改')
        kind = incoming.get('kind')
        if kind not in KINDS or (old and old['kind'] != kind) or (matching and matching['kind'] != kind):
            raise ValueError('拓扑对象类型无效或与已识别身份冲突')
        mode = incoming.get('mode', 'registered')
        status = incoming.get('identification_status', 'unknown')
        if mode not in MODES or status not in ('identified', 'unknown'):
            raise ValueError('来源模式或识别状态无效')
        if old and old['mode'] != mode:
            raise ValueError('已有拓扑来源模式不可修改；请使用独立来源命名空间')
        confirmed = boolean(incoming.get('confirmed', False), 'confirmed')
        if status == 'unknown' and confirmed:
            raise ValueError('待识别对象不可直接标记为已确认')
        metadata = incoming.get('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata 必须为对象')
        metadata = dict(metadata)
        for field in ('user_address', 'object_type'):
            if field in body:
                metadata[field] = required_text(body[field], field, False, 500)
        reject_secrets(metadata)
        evidence = evidence_list(incoming.get('evidence', []), required=confirmed)
        device_id, point_id = incoming.get('device_id') or None, incoming.get('point_id') or None
        if device_id:
            if kind != 'equipment' or status != 'identified':
                raise ValueError('只有已识别物理设备能关联监测设备')
            self.store.device(device_id)
        if point_id:
            if kind != 'point' or status != 'identified':
                raise ValueError('只有已识别测点能关联测量测点')
            self.store.point(point_id)
        if old and ((old['device_id'] and old['device_id'] != device_id) or (old['point_id'] and old['point_id'] != point_id)):
            raise ValueError('已有档案或历史关联不可替换')
        if old and status == 'unknown' and self.db.execute("SELECT 1 FROM topology_relationships WHERE confirmation_status='confirmed' AND (source_id=? OR target_id=?)", (identifier, identifier)).fetchone():
            raise ValueError('已确认关系的对象不能改为待识别')
        stamp = utc_now()
        fields = ('manufacturer', 'model', 'address', 'interface_id', 'protocol')
        extras = [required_text(incoming.get(field, ''), field, False, 500) for field in fields]
        name = required_text(incoming.get('name', ''), '对象名称', maximum=200)
        try:
            self.db.execute('''INSERT INTO topology_nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,manufacturer=excluded.manufacturer,
                model=excluded.model,address=excluded.address,interface_id=excluded.interface_id,protocol=excluded.protocol,
                mode=excluded.mode,identification_status=excluded.identification_status,confirmed=excluded.confirmed,
                device_id=excluded.device_id,point_id=excluded.point_id,metadata=excluded.metadata,evidence=excluded.evidence,updated_at=excluded.updated_at''',
                (identifier, namespace, external, kind, name, *extras, mode, status, confirmed, device_id, point_id, json_text(metadata), json_text(evidence), incoming.get('created_at', stamp), stamp))
        except Exception as exc:
            import sqlite3
            if isinstance(exc, sqlite3.IntegrityError):
                raise ValueError('拓扑档案关联或稳定身份已存在') from exc
            raise
        return self.node(identifier)

    def relationships(self):
        return [self._decode_relationship(row) for row in self.db.execute('SELECT * FROM topology_relationships ORDER BY source_id,target_id,relation_type')]

    def save_relationship(self, body):
        with self.store.transaction():
            result = self._write_relationship(body)
            self.store._audit('save', 'topology_relationship', result['id'], body)
            return result

    def _write_relationship(self, body):
        if not isinstance(body, dict):
            raise ValueError('关系必须是对象')
        prior = None
        if body.get('id'):
            prior = self.db.execute('SELECT * FROM topology_relationships WHERE id=?', (body['id'],)).fetchone()
        incoming = dict(self._decode_relationship(prior) if prior else {}, **body)
        source = self.node(required_text(incoming.get('source_id', ''), '来源拓扑 ID'))
        target = self.node(required_text(incoming.get('target_id', ''), '目标拓扑 ID'))
        relation = incoming.get('relation_type')
        status = incoming.get('confirmation_status', 'unconfirmed')
        if relation not in RELATIONS or status not in CONFIRMATIONS or source['id'] == target['id']:
            raise ValueError('关系类型、确认状态或关联对象无效')
        if relation == 'controls' and (source['kind'] != 'controller' or target['kind'] != 'equipment'):
            raise ValueError('controls 必须关联控制器与物理设备')
        if relation == 'has_point' and (source['kind'] not in ('equipment', 'controller') or target['kind'] != 'point'):
            raise ValueError('has_point 必须关联设备或控制器与测点')
        if relation in HIERARCHY and (source['kind'] == 'point' or target['kind'] == 'point'):
            raise ValueError('网络及层级关系不可替代测点关系')
        if status == 'confirmed' and (source['identification_status'] != 'identified' or target['identification_status'] != 'identified'):
            raise ValueError('待识别对象的关系不可确认')
        evidence = evidence_list(incoming.get('evidence', []), required=True)
        metadata = incoming.get('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata 必须为对象')
        reject_secrets(metadata)
        identifier = required_text(incoming.get('id') or stable_id('REL', source['id'], target['id'], relation), '关系 ID', maximum=200)
        matching = self.db.execute('SELECT id FROM topology_relationships WHERE source_id=? AND target_id=? AND relation_type=?', (source['id'], target['id'], relation)).fetchone()
        if matching and matching['id'] != identifier:
            raise ValueError('同一类型的关联关系已存在')
        if prior and (prior['source_id'] != source['id'] or prior['target_id'] != target['id'] or prior['relation_type'] != relation):
            raise ValueError('关系端点及类型不可修改；请使用独立关系')
        if relation in HIERARCHY:
            cyclic = self.db.execute('''WITH RECURSIVE descendants(id) AS (
                SELECT target_id FROM topology_relationships WHERE source_id=? AND relation_type IN('contains','connected_to') AND id<>?
                UNION SELECT r.target_id FROM topology_relationships r JOIN descendants d ON r.source_id=d.id
                WHERE r.relation_type IN('contains','connected_to') AND r.id<>?) SELECT 1 FROM descendants WHERE id=?''',
                (target['id'], identifier, identifier, source['id'])).fetchone()
            if cyclic:
                raise ValueError('此连接会形成循环层级')
        stamp = utc_now()
        self.db.execute('''INSERT INTO topology_relationships VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            confirmation_status=excluded.confirmation_status,evidence=excluded.evidence,metadata=excluded.metadata,updated_at=excluded.updated_at''',
            (identifier, source['id'], target['id'], relation, status, json_text(evidence), json_text(metadata), incoming.get('created_at', stamp), stamp))
        return self._decode_relationship(self.db.execute('SELECT * FROM topology_relationships WHERE id=?', (identifier,)).fetchone())

    def project_legacy(self):
        """Project newly added v1 assets too, without duplicating adopted assets."""
        added_nodes = added_relationships = 0
        with self.store.transaction():
            for device in self.store.devices():
                existing = self.db.execute('SELECT id FROM topology_nodes WHERE device_id=?', (device['id'],)).fetchone()
                if existing:
                    continue
                self._write_node({'source_key': 'legacy:v01', 'external_id': device['id'], 'kind': 'equipment',
                    'name': device['name'], 'manufacturer': device['manufacturer'], 'model': device['model'],
                    'mode': 'registered', 'identification_status': 'identified', 'confirmed': False, 'device_id': device['id'],
                    'metadata': {'legacy': True, 'location': device['location']},
                    'evidence': [{'source': 'monitoring_devices', 'id': device['id']}], 'created_at': device['created_at']})
                added_nodes += 1
            for point in self.store.points():
                existing = self.db.execute('SELECT id FROM topology_nodes WHERE point_id=?', (point['id'],)).fetchone()
                if existing:
                    continue
                parent = self.db.execute('SELECT id FROM topology_nodes WHERE device_id=?', (point['device_id'],)).fetchone()
                node = self._write_node({'source_key': 'legacy:v01', 'external_id': point['id'], 'kind': 'point',
                    'name': point['name'], 'mode': 'registered', 'identification_status': 'identified', 'point_id': point['id'],
                    'metadata': {'legacy': True, 'quantity': point['quantity'], 'unit': point['unit'],
                        'user_address': point['mapping'].get('user_address', ''), 'object_type': point['mapping'].get('object_type', ''),
                        'mapping_version': point['mapping_version'], 'source_id': point['source_id']},
                    'evidence': [{'source': 'measurement_points', 'id': point['id']}], 'created_at': point['created_at']})
                self._write_relationship({'source_id': parent['id'], 'target_id': node['id'], 'relation_type': 'has_point',
                    'confirmation_status': 'confirmed', 'evidence': [{'source': 'measurement_points.device_id', 'id': point['id']}]})
                added_nodes += 1
                added_relationships += 1
        return {'nodes_added': added_nodes, 'relationships_added': added_relationships}

    def discovery_batches(self):
        return [self._decode_batch(row) for row in self.db.execute('SELECT * FROM discovery_batches ORDER BY created_at DESC,id DESC')]

    @staticmethod
    def _decode_batch(row):
        result = dict(row)
        for field in ('raw_evidence', 'result', 'adoption_result'):
            result[field] = json.loads(result[field]) if result[field] else None
        result['batch_id'] = result['id']
        result['records_count'] = len(result['result']['records'])
        result['points_count'] = len(result['result'].get('points', []))
        result['relationships_count'] = len(result['result'].get('relationships', []))
        return result

    def discovery_records(self, batch_id=None):
        query, args = ('SELECT * FROM discovery_records WHERE batch_id=? ORDER BY kind,external_id', (batch_id,)) if batch_id else ('SELECT * FROM discovery_records ORDER BY created_at DESC,batch_id,kind,external_id', ())
        items = []
        for row in self.db.execute(query, args):
            stored = dict(row)
            payload = json.loads(stored.pop('payload'))
            batch = self.db.execute('SELECT source_key,provider_id,mode,discovered_at FROM discovery_batches WHERE id=?', (row['batch_id'],)).fetchone()
            payload.setdefault('confirmed', False)
            if row['adopted_node_id']:
                payload['confirmed'] = self.node(row['adopted_node_id'])['confirmed']
            items.append(dict(payload, **dict(batch), **stored))
        return items

    def _validate_result(self, result):
        if not isinstance(result, dict):
            raise ValueError('发现结果必须是对象')
        namespace = required_text(result.get('source_key', ''), '来源命名空间', maximum=500)
        provider = required_text(result.get('provider_id', ''), 'Provider ID', maximum=200)
        mode = result.get('mode')
        if mode not in MODES[:3]:
            raise ValueError('发现结果来源模式无效')
        stamp = normalize_time(result.get('discovered_at', utc_now()))
        normalized = dict(result, source_key=namespace, provider_id=provider, mode=mode, discovered_at=stamp)
        for key in ('records', 'relationships', 'points', 'samples'):
            items = normalized.setdefault(key, [])
            if not isinstance(items, list) or len(items) > 100000:
                raise ValueError(key + '必须是有限列表')
        identities = {}
        for record in normalized['records']:
            if not isinstance(record, dict):
                raise ValueError('发现条目必须是对象')
            identity = required_text(record.get('external_id', ''), '外部稳定 ID', maximum=500)
            if identity in identities or record.get('kind') not in KINDS:
                raise ValueError('发现身份重复或类型无效')
            if record.get('identification_status') not in ('identified', 'unknown'):
                raise ValueError('发现识别状态无效')
            required_text(record.get('name', ''), '对象名称', maximum=200)
            evidence_list(record.get('evidence', []), required=record['identification_status'] == 'identified')
            if not isinstance(record.get('metadata', {}), dict):
                raise ValueError('发现 metadata 必须是对象')
            if 'confirmed' in record:
                boolean(record['confirmed'], 'confirmed')
                if record['confirmed'] and record['identification_status'] == 'unknown':
                    raise ValueError('待识别对象不可确认')
            identities[identity] = record
            current = self.db.execute('SELECT kind,mode FROM topology_nodes WHERE source_key=? AND external_id=?', (namespace, identity)).fetchone()
            if current and current['kind'] != record['kind']:
                raise ValueError('发现身份与原有对象类型冲突')
            if current and current['mode'] != mode:
                raise ValueError('发现来源模式与原有来源身份冲突；请使用独立来源命名空间')
        for rel in normalized['relationships']:
            if not isinstance(rel, dict):
                raise ValueError('发现关系必须是对象')
            if rel.get('source_external_id') not in identities or rel.get('target_external_id') not in identities:
                raise ValueError('发现关系引用不存在的外部身份')
            if rel.get('relation_type') not in RELATIONS or rel.get('confirmation_status', 'unconfirmed') not in CONFIRMATIONS:
                raise ValueError('发现关系类型或确认状态无效')
            evidence_list(rel.get('evidence', []), required=True)
            if rel.get('confirmation_status') == 'confirmed' and any(identities[rel[key]]['identification_status'] != 'identified' for key in ('source_external_id', 'target_external_id')):
                raise ValueError('待识别关系不可确认')
        point_ids = set()
        for point in normalized['points']:
            if not isinstance(point, dict):
                raise ValueError('测点候选必须是对象')
            identity = point.get('external_id')
            equipment = identities.get(point.get('equipment_external_id'))
            record = identities.get(identity)
            if identity in point_ids or not record or record['kind'] != 'point' or not equipment or equipment['kind'] != 'equipment':
                raise ValueError('测点身份或设备引用无效')
            controller = identities.get(point.get('controller_external_id')) if point.get('controller_external_id') else None
            if point.get('controller_external_id') and (not controller or controller['kind'] != 'controller'):
                raise ValueError('测点控制器引用无效')
            for field in ('name', 'quantity'):
                required_text(point.get(field, ''), field, maximum=200)
            required_text(point.get('unit') or '', 'unit', required=point.get('quantity') != 'unknown', maximum=50)
            if not isinstance(point.get('mapping', {}), dict):
                raise ValueError('测点 mapping 必须是对象')
            point_ids.add(identity)
        for sample in normalized['samples']:
            if not isinstance(sample, dict) or sample.get('point_external_id') not in point_ids:
                raise ValueError('采样测点引用无效')
            normalize_time(sample.get('timestamp'))
            required_text(sample.get('record_id', ''), '采样原始 ID', maximum=500)
            quality = sample.get('quality', 'good')
            if quality not in ('good', 'uncertain', 'stale', 'bad'):
                raise ValueError('采样质量无效')
            value = sample.get('value')
            if value is None and quality not in ('bad', 'uncertain'):
                raise ValueError('缺失值不能作为有效采样')
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError('采样必须为有限数值')
        normalized.setdefault('raw_evidence', {})
        if not isinstance(normalized['raw_evidence'], dict):
            raise ValueError('raw_evidence 必须是对象')
        reject_secrets(normalized)
        # Keep the provider payload independent from caller mutation.
        return json.loads(json_text(normalized))

    def save_discovery(self, result):
        normalized = self._validate_result(result)
        identifier, stamp = 'DISC-' + uuid4().hex, utc_now()
        with self.store.transaction():
            self.db.execute('INSERT INTO discovery_batches VALUES(?,?,?,?,?,?,?,?,?,?)',
                (identifier, normalized['source_key'], normalized['provider_id'], normalized['mode'], normalized['discovered_at'],
                 json_text(normalized['raw_evidence']), json_text(normalized), stamp, None, None))
            for record in normalized['records']:
                record_id = stable_id('CAND', identifier, record['external_id'])
                self.db.execute('INSERT INTO discovery_records VALUES(?,?,?,?,?,?,?,?)',
                    (record_id, identifier, record['external_id'], record['kind'], json_text(record), 'pending', None, stamp))
            self.store._audit('discover', 'discovery_batch', identifier, {'source_key': normalized['source_key'], 'records': len(normalized['records'])})
        return dict(normalized, batch_id=identifier, records_count=len(normalized['records']),
                    points_count=len(normalized['points']), relationships_count=len(normalized['relationships']))

    def adopt_batch(self, batch_id, body=None):
        body = {} if body is None else body
        if not isinstance(body, dict):
            raise ValueError('确认选项必须是对象')
        confirm = boolean(body.get('confirm_relationships', False), 'confirm_relationships')
        with self.store.transaction():
            row = self.db.execute('SELECT * FROM discovery_batches WHERE id=?', (batch_id,)).fetchone()
            if row is None:
                raise KeyError(batch_id)
            if row['adopted_at']:
                result = json.loads(row['adoption_result'])
                return dict(result, already_adopted=True, nodes_added=0, nodes_existing=len(result['node_ids']), devices_added=0, points_added=0, readings_added=0)
            payload = self._validate_result(json.loads(row['result']))
            namespace, mode = payload['source_key'], payload['mode']
            result = {'batch_id': batch_id, 'nodes_added': 0, 'nodes_existing': 0, 'devices_added': 0,
                      'points_added': 0, 'relationships_added': 0, 'readings_added': 0, 'readings_skipped': 0,
                      'source_ids': [], 'node_ids': [], 'device_ids': [], 'point_ids': [], 'pending_records': 0}
            by_external, sources = {}, {}
            for record in payload['records']:
                identity = record['external_id']
                node_id = stable_id('NODE', namespace, identity)
                old_row = self.db.execute('SELECT * FROM topology_nodes WHERE source_key=? AND external_id=?', (namespace, identity)).fetchone()
                old = self._decode_node(old_row)
                if old:
                    node_id = old['id']
                known = record['identification_status'] == 'identified'
                device_id = old['device_id'] if old else None
                point_id = old['point_id'] if old else None
                if record['kind'] == 'equipment' and known:
                    if not device_id:
                        device_id = stable_id('MON', namespace, identity)
                        self.store.save_device({'id': device_id, 'code': device_id, 'name': record['name'],
                            'manufacturer': record.get('manufacturer', ''), 'model': record.get('model', ''),
                            'metadata': {'discovery_source': namespace, 'external_id': identity, 'mode': mode}})
                        result['devices_added'] += 1
                    source_id = stable_id('SRC', namespace, identity, mode)
                    config = self._source_config(payload, record, batch_id)
                    if not self.db.execute('SELECT 1 FROM data_sources WHERE id=?', (source_id,)).fetchone():
                        self.store.save_source({'id': source_id, 'device_id': device_id,
                            'driver_id': 'simulation_site' if mode == 'simulation' else ('csv' if mode == 'offline' else record.get('metadata', {}).get('driver_id', record.get('protocol', 'unknown'))),
                            'config': config, 'enabled': False, 'authorized': False})
                    sources[identity] = source_id
                    result['source_ids'].append(source_id)
                    result['device_ids'].append(device_id)
                # A later unidentifiable response does not erase an identified asset.
                status = old['identification_status'] if old and old['identification_status'] == 'identified' and not known else record['identification_status']
                merged = dict(record, id=node_id, source_key=namespace, mode=mode, device_id=device_id, point_id=point_id,
                    identification_status=status, confirmed=(old['confirmed'] if old else False) or known)
                node = self._write_node(merged)
                by_external[identity] = node
                result['nodes_existing' if old else 'nodes_added'] += 1
                result['node_ids'].append(node_id)
                candidate_status = 'adopted' if known else 'pending'
                result['pending_records'] += not known
                self.db.execute('UPDATE discovery_records SET candidate_status=?,adopted_node_id=? WHERE batch_id=? AND external_id=?',
                    (candidate_status, node_id, batch_id, identity))
            for point in payload['points']:
                node = by_external[point['external_id']]
                equipment = by_external[point['equipment_external_id']]
                if node['identification_status'] != 'identified' or not equipment['device_id']:
                    continue
                source_id = sources[point['equipment_external_id']]
                point_id = node['point_id'] or stable_id('PT', namespace, point['external_id'])
                controller = by_external.get(point.get('controller_external_id'))
                mapping = dict(point.get('mapping', {}), site_id=self.store.source(source_id)['config'].get('site_id', namespace),
                    equipment_id=point['equipment_external_id'], point_key=point['external_id'], user_address=point.get('user_address', ''), object_type=point.get('object_type', ''),
                    controller_external_id=point.get('controller_external_id', ''), controller_node_id=controller['id'] if controller else None)
                metadata = dict(node['metadata'], user_address=point.get('user_address', ''), object_type=point.get('object_type', ''),
                    quantity=point['quantity'], unit=point['unit'], source_id=source_id,
                    controller_external_id=point.get('controller_external_id', ''), controller_node_id=controller['id'] if controller else None)
                old_point = self.store.point(point_id) if node['point_id'] else None
                if old_point:
                    def native_mapping(value):
                        # site_id is a local transport setting, not an imported
                        # Tag identity. Attaching in-memory samples must not make
                        # the unchanged uploaded native mapping conflict.
                        return {k: v for k, v in value.items() if not k.startswith('semantic_')
                                and not (k == 'site_id' and value.get('adapter_id'))}
                    reviewed = old_point['mapping'].get('semantic_status') in ('REVIEWED', 'VERIFIED')
                    if old_point['device_id'] != equipment['device_id'] or (not reviewed and old_point['unit'] != point['unit']) or native_mapping(old_point['mapping']) != native_mapping(mapping) or old_point['source_id'] != source_id:
                        raise ValueError('重复发现的测点归属或映射冲突；请人工创建新映射版本')
                else:
                    name = point['name']
                    if self.db.execute('SELECT 1 FROM measurement_points WHERE device_id=? AND name=?', (equipment['device_id'], name)).fetchone():
                        name = (name[:150] + ' [' + point['external_id'][-40:] + ']')[:200]
                    self.store.save_point({'id': point_id, 'device_id': equipment['device_id'], 'name': name, 'quantity': point['quantity'],
                        'unit': point['unit'], 'source_id': source_id, 'mapping': mapping, 'enabled': True})
                    result['points_added'] += 1
                from .semantics import Semantics
                Semantics(self.store).record(self.store.point(point_id))
                current_point = self.store.point(point_id)
                metadata.update(quantity=current_point['quantity'], unit=current_point['unit'],
                                semantic_status=current_point['mapping'].get('semantic_status', 'UNVERIFIED'))
                node = self._write_node(dict(node, point_id=point_id, metadata=metadata,
                    user_address=point.get('user_address', ''), object_type=point.get('object_type', '')))
                by_external[point['external_id']] = node
                result['point_ids'].append(point_id)
                # The explicit point ownership is itself evidence, not an inferred controller.
                logical = equipment['metadata'].get('logical_only') is True
                self._adopt_relation({'source_id': equipment['id'], 'target_id': node['id'], 'relation_type': 'has_point',
                    'confirmation_status': 'confirmed' if not logical or confirm else 'unconfirmed',
                    'metadata': {'relationship_kind': 'opc_group' if logical else 'point_ownership', 'physical_link_verified': not logical},
                    'evidence': [{'source': 'discovery.points.equipment_external_id', 'source_key': namespace, 'external_id': point['external_id']}]}, result)
                if controller:
                    self._adopt_relation({'source_id': controller['id'], 'target_id': node['id'], 'relation_type': 'has_point',
                        'confirmation_status': ('confirmed' if not logical or confirm else 'unconfirmed') if controller['identification_status'] == 'identified' else 'unknown',
                        'metadata': {'relationship_kind': 'opc_group' if logical else 'point_ownership', 'physical_link_verified': not logical},
                        'evidence': [{'source': 'discovery.points.controller_external_id', 'source_key': namespace,
                                      'external_id': point['external_id'], 'controller_external_id': controller['external_id']}]}, result)
            for relationship in payload['relationships']:
                source = by_external[relationship['source_external_id']]
                target = by_external[relationship['target_external_id']]
                status = relationship.get('confirmation_status', 'unconfirmed')
                if confirm and status == 'unconfirmed' and source['identification_status'] == target['identification_status'] == 'identified':
                    status = 'confirmed'
                self._adopt_relation(dict(relationship, source_id=source['id'], target_id=target['id'], confirmation_status=status), result)
            if mode == 'offline' and payload['samples']:
                readings = []
                for sample in payload['samples']:
                    node = by_external[sample['point_external_id']]
                    if not node['point_id']:
                        raise ValueError('待识别测点的离线采样不能纳入历史')
                    point = self.store.point(node['point_id'])
                    readings.append({'id': stable_id('RD', namespace, sample['point_external_id'], sample['record_id']),
                        'device_id': point['device_id'], 'point_id': point['id'], 'source_id': point['source_id'],
                        'value': sample['value'], 'raw_value': sample.get('raw_value', sample['value']), 'unit': sample.get('unit', point['unit']),
                        'quality': sample.get('quality', 'good'), 'source_type': 'csv', 'observed_at': sample['timestamp'],
                        'mapping_version': point['mapping_version'], 'idempotency_key': stable_id('offline', namespace, sample['point_external_id'], sample['record_id'])})
                imported = self.store.insert_readings(readings)
                result['readings_added'], result['readings_skipped'] = imported['imported'], imported['skipped']
            self.db.execute('UPDATE discovery_batches SET adopted_at=?,adoption_result=? WHERE id=?', (utc_now(), json_text(result), batch_id))
            self.store._audit('adopt', 'discovery_batch', batch_id, result)
            return result

    @staticmethod
    def _source_config(payload, record, batch_id):
        metadata = record.get('metadata', {})
        if payload['mode'] == 'simulation':
            return {'simulation': True, 'site_id': metadata.get('site_id', payload.get('raw_evidence', {}).get('site_id', payload['source_key'])),
                    'equipment_id': metadata.get('equipment_id', record['external_id']),
                    'scenario': metadata.get('scenario', 'honeywell')}
        if payload['mode'] == 'known_protocol':
            config = metadata.get('config', {})
            if not isinstance(config, dict):
                raise ValueError('已知协议来源配置必须是对象')
            return dict(config, provenance={'source_key': payload['source_key'], 'provider_id': payload['provider_id'], 'batch_id': batch_id})
        return {'offline': payload['mode'] == 'offline', 'namespace': payload['source_key'],
                'provenance': {'source_key': payload['source_key'], 'provider_id': payload['provider_id'], 'batch_id': batch_id}}

    def _adopt_relation(self, relationship, result):
        prior = self.db.execute('SELECT * FROM topology_relationships WHERE source_id=? AND target_id=? AND relation_type=?',
            (relationship['source_id'], relationship['target_id'], relationship['relation_type'])).fetchone()
        if prior:
            relationship = dict(relationship, id=prior['id'])
            # Preserve manual confirmation on repeat discovery unless new evidence is unknown.
            if prior['confirmation_status'] == 'confirmed' and relationship['confirmation_status'] == 'unconfirmed':
                relationship['confirmation_status'] = 'confirmed'
            relationship['evidence'] = self._decode_relationship(prior)['evidence'] + [item for item in relationship['evidence'] if item not in json.loads(prior['evidence'])]
        self._write_relationship(relationship)
        result['relationships_added'] += not bool(prior)

    def topology(self):
        self.project_legacy()
        nodes, relationships = self.nodes(), self.relationships()
        parented = {rel['target_id'] for rel in relationships if rel['relation_type'] in ('contains', 'connected_to', 'controls', 'has_point')}
        roots = [node['id'] for node in nodes if node['id'] not in parented]
        return {'nodes': nodes, 'relationships': relationships, 'roots': roots, 'summary': self.summarize()}

    def summarize(self):
        counts = {kind: self.db.execute('SELECT COUNT(*) FROM topology_nodes WHERE kind=?', (kind,)).fetchone()[0] for kind in KINDS}
        return {'interfaces': counts['interface'], 'gateways': counts['gateway'], 'channels': counts['channel'],
                'controllers': counts['controller'], 'equipment': counts['equipment'], 'points': counts['point'],
                'unknown': self.db.execute("SELECT COUNT(*) FROM topology_nodes WHERE identification_status='unknown'").fetchone()[0],
                'unconfirmed_relationships': self.db.execute("SELECT COUNT(*) FROM topology_relationships WHERE confirmation_status<>'confirmed'").fetchone()[0],
                'discovery_batches': self.db.execute('SELECT COUNT(*) FROM discovery_batches').fetchone()[0]}
