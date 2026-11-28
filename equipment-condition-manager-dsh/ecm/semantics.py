"""Human-reviewed physical semantics; good transport quality is independent."""
import json
from .storage import json_text, required_text, reject_secrets, utc_now

STATUSES = ('UNVERIFIED', 'REVIEWED', 'VERIFIED')


def point_contract(point):
    mapping = point.get('mapping', {})
    status = mapping.get('semantic_status', 'UNVERIFIED')
    return dict(point, semantic_status=status,
                verification_status=status,
                semantic_key=mapping.get('semantic_key'),
                native_tag=mapping.get('native_tag', mapping.get('user_address', '')),
                native_address=mapping.get('native_address', mapping.get('user_address', mapping.get('address', ''))),
                full_item_id=mapping.get('full_item_id', mapping.get('native_tag', '')),
                raw_type=mapping.get('raw_type', mapping.get('object_type', 'unknown')),
                display_unit=point.get('unit') or None,
                semantic_evidence=mapping.get('semantic_evidence', []),
                semantic_reviewer=mapping.get('semantic_reviewer', ''))


class Semantics:
    def __init__(self, store):
        self.store = store

    def record(self, point):
        mapping = point['mapping']
        status = mapping.get('semantic_status', 'UNVERIFIED')
        if status not in STATUSES:
            raise ValueError('测点语义状态无效')
        self.store.db.execute('''INSERT OR IGNORE INTO point_semantics VALUES(?,?,?,?,?,?,?,?,?)''',
            (point['id'], point['mapping_version'], status, mapping.get('semantic_key'),
             point['quantity'], point['unit'], mapping.get('semantic_reviewer', ''),
             json_text(mapping.get('semantic_evidence', [])), utc_now()))

    def bind(self, identifier, body):
        point = self.store.point(identifier)
        status = body.get('status', 'REVIEWED')
        if status not in STATUSES:
            raise ValueError('语义状态必须为 UNVERIFIED、REVIEWED 或 VERIFIED')
        if type(body.get('expected_mapping_version')) is not int or body['expected_mapping_version'] != point['mapping_version']:
            raise ValueError('映射版本已改变，请刷新后重新核对')
        reviewer = required_text(body.get('reviewer', ''), '审核人', maximum=200)
        evidence = body.get('evidence')
        if not isinstance(evidence, list) or not evidence or len(evidence) > 100 or any(not isinstance(x, (str, dict)) or not x for x in evidence):
            raise ValueError('语义绑定必须包含可追踪的非空证据列表')
        reject_secrets(evidence)
        if status == 'UNVERIFIED':
            key, quantity, unit = None, 'unknown', ''
        else:
            key = required_text(body.get('semantic_key', ''), '语义标识', maximum=200)
            quantity = required_text(body.get('quantity', ''), '物理量', maximum=100)
            unit = required_text(body.get('unit', ''), '经核对单位', maximum=50)
            if quantity == 'unknown':
                raise ValueError('已审核语义不能仍为 unknown')
        mapping = dict(point['mapping'], semantic_status=status, semantic_key=key,
                       semantic_unit=unit, semantic_quantity=quantity,
                       semantic_evidence=evidence, semantic_reviewer=reviewer,
                       semantic_reviewed_at=utc_now())
        version = point['mapping_version'] + 1
        # Existing mappings/readings keep their old units and meaning. Only the
        # current point and a new immutable mapping version receive this binding.
        with self.store.transaction():
            self.record(point)
            self.store.db.execute('UPDATE measurement_points SET mapping=?,mapping_version=?,quantity=?,unit=?,updated_at=? WHERE id=?',
                                  (json_text(mapping), version, quantity, unit, utc_now(), identifier))
            self.store.db.execute('INSERT INTO point_mappings VALUES(?,?,?,?,?)',
                                  (identifier, version, point['source_id'], json_text(mapping), utc_now()))
            result = self.store.point(identifier)
            self.record(result)
            self.store._audit('bind_semantics', 'point', identifier,
                              {'old_version': point['mapping_version'], 'new_version': version,
                               'status': status, 'reviewer': reviewer, 'evidence': evidence})
        return point_contract(result)

    def history(self, identifier):
        self.store.point(identifier)
        rows = self.store.db.execute('SELECT * FROM point_semantics WHERE point_id=? ORDER BY version', (identifier,))
        return [dict(row, evidence=json.loads(row['evidence'])) for row in rows]


def reading_contract(store, reading):
    meta = store.db.execute('SELECT * FROM reading_metadata WHERE reading_id=?', (reading['id'],)).fetchone()
    result = dict(reading)
    if meta:
        result.update({k: meta[k] for k in meta.keys() if k != 'reading_id'})
    else:
        source = store.source(reading['source_id'])
        origin = 'SIMULATED' if source['config'].get('simulation') is True else ('IMPORTED' if source['driver_id'] == 'csv' else 'UNVERIFIED')
        result.update(sample_origin=origin, semantic_status='UNVERIFIED', semantic_key=None,
                      source_timestamp=None, raw_type='unknown', native_tag='')
    result['data_origin'] = result['sample_origin']
    result['verification_status'] = result['semantic_status']
    result['display_unit'] = result['unit'] or None
    if store.db.execute("SELECT 1 FROM sqlite_master WHERE name='opc_sample_metadata'").fetchone():
        extra = store.db.execute('SELECT * FROM opc_sample_metadata WHERE reading_id=?', (reading['id'],)).fetchone()
        if extra:
            result.update(mapping_id=extra['mapping_id'], protocol=extra['protocol'],
                raw_quality_code=json.loads(extra['raw_quality_code']), server_timestamp=extra['server_timestamp'],
                conversion_rule_version=extra['conversion_rule_version'], conversion=json.loads(extra['conversion']),
                ordering_status=extra['ordering_status'], event_key=extra['event_key'],
                sample_origin=extra['test_source_status'])
            result['data_origin']=result['sample_origin']
    return result
