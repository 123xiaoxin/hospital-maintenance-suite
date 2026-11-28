"""Repeatable, read-only migration of the former workbench's ECM-owned records."""
from contextlib import closing
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

from .imports import stable_id
from .storage import Store, canonical_path, json_text, normalize_time, utc_now


def _snapshot(path):
    path = canonical_path(path)
    if not path.is_file():
        raise ValueError('旧数据库不存在')
    physical_before = hashlib.sha256(path.read_bytes()).hexdigest()
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute('PRAGMA query_only=ON')
        source.execute('BEGIN')
        tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'workbench_state' not in tables:
            raise ValueError('源库缺少 workbench_state；不是支持的整合工作台数据库')
        state_row = source.execute('SELECT payload FROM workbench_state WHERE id=1').fetchone()
        if state_row is None:
            raise ValueError('源库没有工作台台账')
        state = json.loads(state_row['payload'])
        devices = state.get('devices')
        if not isinstance(devices, list):
            raise ValueError('原设备台账格式无效')
        measurements = [dict(r) for r in source.execute('SELECT * FROM measurements ORDER BY device_id,timestamp,point')] if 'measurements' in tables else []
        notes = [dict(r) for r in source.execute('SELECT * FROM field_notes ORDER BY id')] if 'field_notes' in tables else []
        settings_row = source.execute('SELECT payload FROM field_settings WHERE id=1').fetchone() if 'field_settings' in tables else None
        settings = json.loads(settings_row['payload']) if settings_row else {}
        counts = {name: source.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0] for name in sorted(tables)}
        snapshot = {'devices': sorted(devices, key=lambda d: d.get('id', '')), 'measurements': measurements, 'notes': notes, 'settings': settings}
        logical_hash = hashlib.sha256(json_text(snapshot).encode()).hexdigest()
        source.rollback()
    physical_after = hashlib.sha256(path.read_bytes()).hexdigest()
    if physical_before != physical_after:
        raise ValueError('读取期间原数据库发生变化；请暂停原工作台写入后重试')
    return snapshot, counts, logical_hash, physical_before


def migrate_legacy(source_path, store_or_path, external_system='maintenance_workbench'):
    """Never load the old application's Store: that constructor mutates its schema."""
    path = canonical_path(source_path)
    target_path = store_or_path.path if isinstance(store_or_path, Store) else canonical_path(store_or_path)
    if target_path == path:
        raise ValueError('迁移目标不能为旧数据库')
    snapshot, counts, logical_hash, physical_hash = _snapshot(path)
    owns_store = not isinstance(store_or_path, Store)
    store = Store(store_or_path) if owns_store else store_or_path
    source_key = str(path)
    try:
        mapping, imported_observations = {}, 0
        rows = []
        with store.transaction():
            seen = set()
            for old in snapshot['devices']:
                if not isinstance(old, dict) or not isinstance(old.get('id'), str) or not old['id'].strip() or old['id'] in seen:
                    raise ValueError('原设备缺少稳定 ID 或稳定 ID 重复')
                asset_id = old['id']
                seen.add(asset_id)
                linked = store.db.execute('SELECT device_id FROM external_asset_links WHERE system=? AND asset_id=?', (external_system, asset_id)).fetchone()
                monitoring_id = linked['device_id'] if linked else stable_id('MON-', external_system, asset_id)
                mapping[asset_id] = monitoring_id
                try:
                    store.device(monitoring_id)
                except KeyError:
                    metadata = {'legacy_asset_id': asset_id, 'legacy_source': source_key, 'legacy_asset': old}
                    store.save_device({'id': monitoring_id, 'code': old.get('code') or monitoring_id, 'name': old.get('name') or asset_id,
                                       'location': old.get('location', ''), 'model': old.get('model', ''),
                                       'manufacturer': old.get('vendor', ''), 'metadata': metadata})
                store.link_asset({'system': external_system, 'asset_id': asset_id, 'device_id': monitoring_id,
                                  'metadata': {'source': source_key, 'legacy_code': old.get('code', '')}})
            for old in snapshot['measurements']:
                if old['device_id'] not in mapping:
                    raise ValueError('原测量引用不存在的稳定设备 ID')
                device_id = mapping[old['device_id']]
                name, unit = old['point'], old['unit']
                point_id = stable_id('PT-LEGACY-', external_system, old['device_id'], name)
                source_id = stable_id('SRC-LEGACY-', external_system, old['device_id'], old.get('source', 'legacy'))
                try:
                    store.source(source_id)
                except KeyError:
                    store.save_source({'id': source_id, 'device_id': device_id, 'driver_id': 'csv', 'enabled': False, 'authorized': False,
                                       'config': {'legacy_source': source_key, 'legacy_source_type': old.get('source', 'legacy')}})
                try:
                    point = store.point(point_id)
                except KeyError:
                    point = store.save_point({'id': point_id, 'device_id': device_id, 'name': name, 'unit': unit,
                                              'quantity': 'unknown', 'mapping': {}, 'source_id': None})
                if point['unit'] != unit:
                    raise ValueError('旧数据同一测点单位不一致')
                identity = (external_system, old['device_id'], old['timestamp'], name)
                rows.append({'device_id': device_id, 'point_id': point_id, 'value': old['value'], 'unit': unit, 'raw_value': old['value'],
                             'quality': 'good', 'source_type': 'legacy:' + old.get('source', 'csv'),
                             'observed_at': normalize_time(old['timestamp']), 'mapping_version': 1, 'source_id': source_id,
                             'idempotency_key': 'legacy:' + hashlib.sha256(json_text(identity).encode()).hexdigest()})
            reading_result = store.insert_readings(rows)
            for old in snapshot['notes']:
                if old['device_id'] not in mapping:
                    raise ValueError('原观察引用不存在的稳定设备 ID')
                identifier = stable_id('OBS-LEGACY-', external_system, old['id'])
                note_hash = hashlib.sha256(json_text(old).encode()).hexdigest()
                if store.db.execute('SELECT 1 FROM observations WHERE id=?', (identifier,)).fetchone():
                    existing = store._one('observations', identifier)
                    if existing['metadata'].get('legacy_note_sha256') == note_hash:
                        continue
                    expected = (mapping[old['device_id']], old['phenomenon'], old['hypothesis'], old['conclusion'], old['status'])
                    actual = tuple(existing[key] for key in ('device_id', 'phenomenon', 'hypothesis', 'conclusion', 'status'))
                    if actual != expected:
                        raise ValueError('原观察与已迁移记录不同，请人工核对')
                    continue
                body = {'id': identifier, 'device_id': mapping[old['device_id']], 'phenomenon': old['phenomenon'],
                        'hypothesis': old['hypothesis'], 'conclusion': old['conclusion'], 'status': old['status'],
                        'created_at': old['created_at'], 'observed_at': old['created_at'],
                        'metadata': {'legacy_note_id': old['id'], 'legacy_source': source_key, 'legacy_note_sha256': note_hash}}
                if old['status'] == 'resolved':
                    body['resolved_at'] = old['resolved_at'] or old['created_at']
                store.save_observation(body)
                if old['status'] == 'resolved':
                    store.db.execute('INSERT INTO validation_records VALUES(?,?,?,?,?,?,?,?,?,?)',
                                     (stable_id('VAL-LEGACY-', external_system, old['id']), identifier, mapping[old['device_id']], None, None, None,
                                      json_text({'legacy_note_id': old['id'], 'source': source_key}), old['conclusion'], normalize_time(body['resolved_at']), utc_now()))
                imported_observations += 1
            store.db.execute('INSERT INTO legacy_settings VALUES(?,?) ON CONFLICT(source_key) DO UPDATE SET payload=excluded.payload',
                             (source_key, json_text(snapshot['settings'])))
            target = []
            for incoming in rows:
                saved = store._decode(store.db.execute('SELECT * FROM readings WHERE source_id=? AND idempotency_key=?',
                                                       (incoming['source_id'], incoming['idempotency_key'])).fetchone())
                keys = ('device_id', 'point_id', 'value', 'unit', 'raw_value', 'quality', 'source_type', 'observed_at', 'mapping_version', 'source_id', 'idempotency_key')
                expected = {key: incoming[key] for key in keys}
                actual = {key: saved[key] for key in keys}
                if expected != actual:
                    raise ValueError('迁移关键字段校验失败')
                target.append(actual)
            expected_hash = hashlib.sha256(json_text([{key: r[key] for key in keys} for r in rows]).encode()).hexdigest() if rows else hashlib.sha256(b'[]').hexdigest()
            actual_hash = hashlib.sha256(json_text(target).encode()).hexdigest()
            if expected_hash != actual_hash:
                raise ValueError('迁移规范化记录哈希不一致')
            integrity = store.integrity()
            if not integrity['ok']:
                raise ValueError('目标数据库关联或完整性校验失败')
            _, _, final_logical_hash, final_physical_hash = _snapshot(path)
            if final_logical_hash != logical_hash or final_physical_hash != physical_hash:
                raise ValueError('旧数据库在迁移期间发生外部写入；整批回滚，请暂停后重试')
            report = {'source': source_key, 'source_read_only': True, 'source_file_sha256': physical_hash,
                      'source_payload_sha256': logical_hash, 'source_counts': counts,
                      'expected': {'devices': len(mapping), 'readings': len(rows), 'observations': len(snapshot['notes'])},
                      'imported': {'readings': reading_result['imported'], 'observations': imported_observations},
                      'skipped': {'readings': reading_result['skipped'], 'observations': len(snapshot['notes']) - imported_observations},
                      'device_id_mapping': mapping, 'normalized_readings_sha256': actual_hash, 'integrity': integrity,
                      'migrated_at': utc_now()}
            store.db.execute('INSERT INTO migration_records VALUES(?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET source_hash=excluded.source_hash,report=excluded.report,migrated_at=excluded.migrated_at',
                             (source_key, logical_hash, json_text(report), report['migrated_at']))
            store._audit('migrate', 'legacy_database', source_key, report)
        return report
    finally:
        if owns_store:
            store.close()


def main():
    parser = argparse.ArgumentParser(description='Read-only migration from maintenance workbench into ECM')
    parser.add_argument('--source', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--report')
    args = parser.parse_args()
    if args.report:
        Path(args.report).resolve().parent.mkdir(parents=True, exist_ok=True)
    report = migrate_legacy(args.source, args.target)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(rendered + '\n', encoding='utf-8')
    print(rendered)


if __name__ == '__main__':
    main()
