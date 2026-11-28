"""Two-step CSV imports: validate, persist preview, and commit the exact preview."""
import csv
import hashlib
import io
import json
import math
from uuid import uuid4

from .storage import json_text, normalize_time, required_text, utc_now


FIELDS = ('device_id', 'timestamp', 'point', 'value', 'unit')
OPTIONAL = ('record_id', 'quality', 'raw_value')


def stable_id(prefix, *parts):
    return prefix + hashlib.sha256(json_text(parts).encode('utf-8')).hexdigest()[:24]


class Imports:
    def __init__(self, store):
        self.store = store

    def _normalize(self, row, mapping, namespace):
        get = lambda key, default='': row.get(mapping.get(key, key), default).strip()
        device = self.store.resolve_device(get('device_id'))
        name = required_text(get('point'), '测点名称', maximum=200)
        unit = required_text(get('unit'), '单位', maximum=50)
        timestamp = normalize_time(get('timestamp'))
        try:
            value = float(get('value'))
        except (TypeError, ValueError):
            raise ValueError('数值无效') from None
        if not math.isfinite(value):
            raise ValueError('数值必须有限')
        quality = get('quality') or 'good'
        if quality not in ('good', 'uncertain', 'stale', 'bad'):
            raise ValueError('数据质量无效')
        points = [p for p in self.store.points(device['id']) if p['name'] == name]
        point_id = points[0]['id'] if points else stable_id('PT-CSV-', device['id'], name)
        if points and points[0]['unit'] != unit:
            raise ValueError('采样单位与已有测点不一致')
        source_id = stable_id('SRC-CSV-', device['id'], namespace)
        if points:
            version = self.store.db.execute('SELECT source_id FROM point_mappings WHERE point_id=? AND version=?',
                                            (point_id, points[0]['mapping_version'])).fetchone()
            if version and version['source_id'] and version['source_id'] != source_id:
                raise ValueError('测点已绑定协议来源，请为 CSV 建立独立测点')
        # Explicit upstream record identity wins. Fallback follows the legacy primary key;
        # value never enters the key, so changed retransmissions become conflicts.
        record_id = get('record_id')
        identity = (device['id'], point_id, record_id) if record_id else (device['id'], point_id, timestamp)
        key = 'csv:' + hashlib.sha256(json_text(identity).encode()).hexdigest()
        raw_value = value
        raw_text = get('raw_value')
        if raw_text:
            try:
                raw_value = json.loads(raw_text)
            except json.JSONDecodeError:
                raw_value = raw_text
            json_text(raw_value)
        return {'device_id': device['id'], 'point_id': point_id, 'name': name, 'value': value, 'unit': unit,
                'raw_value': raw_value, 'quality': quality, 'source_type': 'csv', 'observed_at': timestamp,
                'mapping_version': points[0]['mapping_version'] if points else 1,
                'source_id': source_id, 'idempotency_key': key}

    @staticmethod
    def _same(a, b):
        return all(a[k] == b[k] for k in ('device_id', 'point_id', 'value', 'unit', 'raw_value', 'quality', 'observed_at'))

    def preview(self, body):
        if not isinstance(body, dict):
            raise ValueError('导入请求必须是对象')
        raw = body.get('csv', body.get('text', ''))
        if not isinstance(raw, str) or not raw.strip() or len(raw.encode('utf-8')) > 3_000_000:
            raise ValueError('CSV 为空或超过 3 MB')
        namespace = required_text(body.get('source_identity', 'manual'), '来源标识', maximum=200)
        mapping = body.get('column_mapping', body.get('mapping', {}))
        if not isinstance(mapping, dict) or any(k not in (*FIELDS, *OPTIONAL) or not isinstance(v, str) for k, v in mapping.items()):
            raise ValueError('列映射必须为标准字段到 CSV 列名的对象')
        try:
            reader = csv.DictReader(io.StringIO(raw.lstrip('\ufeff'), newline=''), strict=True)
            columns = reader.fieldnames or []
            records = [r for r in reader if any(str(v or '').strip() for v in r.values())]
        except (csv.Error, TypeError):
            raise ValueError('CSV 格式无效') from None
        if not columns or len(columns) != len(set(columns)):
            raise ValueError('CSV 表头为空或重复')
        column_mapping = {field: mapping.get(field, field) for field in FIELDS}
        column_mapping.update({field: mapping.get(field, field) for field in OPTIONAL if mapping.get(field, field) in columns})
        if any(column_mapping[field] not in columns for field in FIELDS):
            raise ValueError('CSV 缺少必需列：' + ','.join(FIELDS))
        if not 1 <= len(records) <= 10000:
            raise ValueError('每批需要 1–10000 行')
        prepared, errors, seen, point_units, duplicates = [], [], {}, {}, 0
        for index, original in enumerate(records, 2):
            try:
                if None in original or any(value is None for value in original.values()):
                    raise ValueError('列数与表头不符')
                record = self._normalize(original, column_mapping, namespace)
                unit_key = (record['device_id'], record['point_id'])
                if unit_key in point_units and point_units[unit_key] != record['unit']:
                    raise ValueError('同一设备测点的单位不一致')
                point_units[unit_key] = record['unit']
                identity = (record['source_id'], record['idempotency_key'])
                previous = seen.get(identity)
                if previous is None:
                    old = self.store.db.execute('SELECT * FROM readings WHERE source_id=? AND idempotency_key=?', identity).fetchone()
                    previous = self.store._decode(old)
                if previous:
                    if not self._same(previous, record):
                        raise ValueError('同一来源记录标识存在不同内容')
                    duplicates += 1
                seen[identity] = record
                prepared.append(record)
            except (ValueError, KeyError, AttributeError) as exc:
                errors.append({'row': index, 'message': str(exc)})
        preview_id = 'IMP-' + uuid4().hex
        result = {'preview_id': preview_id, 'columns': columns, 'column_mapping': column_mapping,
                  'rows': prepared[:20], 'total': len(records), 'valid': len(prepared), 'duplicates': duplicates,
                  'errors': errors, 'sample': prepared[:20], 'can_commit': bool(prepared) and not errors}
        payload = {'rows': prepared, 'source_identity': namespace}
        with self.store.transaction():
            self.store.db.execute('INSERT INTO import_previews(id,payload,result,created_at) VALUES(?,?,?,?)',
                                  (preview_id, json_text(payload), json_text(result), utc_now()))
            self.store._audit('preview', 'import', preview_id, {'total': len(records), 'errors': len(errors)})
        return result

    def commit(self, body):
        identifier = required_text(body.get('preview_id', ''), '预览 ID')
        with self.store.transaction():
            preview = self.store.db.execute('SELECT * FROM import_previews WHERE id=?', (identifier,)).fetchone()
            if preview is None:
                raise KeyError(identifier)
            if preview['committed_at']:
                return dict(json.loads(preview['commit_result']), repeated=True)
            result = json.loads(preview['result'])
            if not result['can_commit']:
                raise ValueError('预检查包含错误，无法提交')
            payload = json.loads(preview['payload'])
            prepared = payload['rows']
            for record in prepared:
                try:
                    self.store.source(record['source_id'])
                except KeyError:
                    self.store.save_source({'id': record['source_id'], 'device_id': record['device_id'], 'driver_id': 'csv',
                                            'config': {'source_identity': payload['source_identity']}, 'enabled': False, 'authorized': False})
                try:
                    point = self.store.point(record['point_id'])
                except KeyError:
                    point = self.store.save_point({'id': record['point_id'], 'device_id': record['device_id'], 'name': record['name'],
                                                  'unit': record['unit'], 'quantity': 'unknown', 'mapping': {}, 'source_id': None})
                if point['unit'] != record['unit'] or point['device_id'] != record['device_id']:
                    raise ValueError('预览后测点已改变；请重新预览')
                # Protocol-bound points have immutable mapping/source lineage: CSV must use
                # a separate offline point, instead of pretending to be a protocol source.
                version = self.store.db.execute('SELECT source_id FROM point_mappings WHERE point_id=? AND version=?',
                                                (record['point_id'], record['mapping_version'])).fetchone()
                if version and version['source_id'] and version['source_id'] != record['source_id']:
                    raise ValueError('测点已绑定协议来源，请为 CSV 建立独立测点')
            normalized = [{k: v for k, v in row.items() if k != 'name'} for row in prepared]
            counts = self.store.insert_readings(normalized)
            response = dict(preview_id=identifier, **counts)
            self.store.db.execute('UPDATE import_previews SET committed_at=?,commit_result=? WHERE id=?',
                                  (utc_now(), json_text(response), identifier))
            self.store._audit('commit', 'import', identifier, response)
        return response
