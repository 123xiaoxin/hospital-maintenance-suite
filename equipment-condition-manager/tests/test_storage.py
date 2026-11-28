import math
from pathlib import Path
import shutil
import sqlite3
import unittest
from uuid import uuid4

from ecm.storage import Store, normalize_time


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / '.test-temp' / ('storage-' + uuid4().hex)
        self.directory.mkdir(parents=True)
        self.store = Store(self.directory / 'ecm.sqlite3')
        self.device = self.store.save_device({'id': 'MON-a', 'code': 'AHU-03', 'name': '机组'})
        self.source = self.store.save_source({'id': 'source-a', 'device_id': 'MON-a', 'driver_id': 'simulation', 'authorized': True, 'enabled': True})
        self.point = self.store.save_point({'id': 'point-a', 'device_id': 'MON-a', 'source_id': 'source-a', 'name': '温度', 'quantity': 'temperature', 'unit': 'degC', 'mapping': {'address': 0}})

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.directory)

    def reading(self, key='r1', stamp='2026-10-08T08:00:00+08:00', value=12.0, **extra):
        return dict({'device_id': 'MON-a', 'point_id': 'point-a', 'source_id': 'source-a', 'source_type': 'simulation',
                     'observed_at': stamp, 'value': value, 'raw_value': value, 'unit': 'degC', 'quality': 'good',
                     'mapping_version': 1, 'idempotency_key': key}, **extra)

    def test_independent_wal_connections_and_persistence(self):
        self.assertEqual(self.store.db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        other = Store(self.directory / 'ecm.sqlite3')
        try:
            self.assertIsNot(other.db, self.store.db)
            self.store.insert_readings([self.reading()])
            self.assertEqual(other.latest('point-a')['value'], 12)
        finally:
            other.close()

    def test_identity_dedupes_transmission_but_preserves_equal_values(self):
        rows = [self.reading(), self.reading('r2', '2026-10-08T00:01:00Z')]
        self.assertEqual(self.store.insert_readings(rows), {'imported': 2, 'skipped': 0})
        self.assertEqual(self.store.insert_readings(rows), {'imported': 0, 'skipped': 2})
        self.assertEqual(self.store.readings('point-a')['total'], 2)

    def test_idempotency_conflict_rolls_back_entire_batch(self):
        self.store.insert_readings([self.reading()])
        with self.assertRaises(ValueError):
            self.store.insert_readings([self.reading('new'), self.reading(value=99)])
        self.assertEqual(self.store.readings('point-a')['total'], 1)

    def test_nonfinite_naive_and_missing_identity_rejected(self):
        for invalid in (self.reading(value=math.nan), self.reading(value=math.inf), self.reading(stamp='2026-10-08T08:00:00'), self.reading(idempotency_key=''), self.reading(raw_value={'bad': math.inf})):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.insert_readings([invalid])
        self.assertEqual(self.store.summary()['readings'], 0)

    def test_failed_reading_remains_missing_not_zero_or_last_good(self):
        self.store.insert_readings([self.reading(), self.reading('failure', '2026-10-08T00:01:00Z', None, quality='bad')])
        last = self.store.latest('point-a')
        self.assertIsNone(last['value'])
        self.assertEqual(last['quality'], 'bad')
        with self.assertRaises(ValueError):
            self.store.insert_readings([self.reading('missing-good', value=None)])

    def test_cross_device_references_rejected(self):
        self.store.save_device({'id': 'MON-b', 'name': '第二设备'})
        with self.assertRaises(ValueError):
            self.store.save_point({'device_id': 'MON-b', 'source_id': 'source-a', 'name': '流量', 'unit': 'L/s'})
        with self.assertRaises(ValueError):
            self.store.insert_readings([self.reading(device_id='MON-b')])
        with self.assertRaises(ValueError):
            self.store.save_source({'id': 'source-a', 'device_id': 'MON-b'})

    def test_authorization_bool_secrets_and_disable(self):
        with self.assertRaises(ValueError):
            self.store.save_source({'device_id': 'MON-a', 'driver_id': 'modbus_tcp', 'enabled': True})
        for config in ({'password': 'plain'}, {'child': {'token': 'plain'}}):
            with self.assertRaises(ValueError):
                self.store.save_source({'device_id': 'MON-a', 'driver_id': 'modbus_tcp', 'config': config})
        with self.assertRaises(ValueError):
            self.store.save_device({'id': 'MON-a', 'enabled': 'false'})
        self.assertFalse(self.store.save_device({'id': 'MON-a', 'enabled': False})['enabled'])

    def test_mapping_version_is_immutable_and_history_keeps_old_version(self):
        self.store.insert_readings([self.reading()])
        with self.assertRaises(ValueError):
            self.store.save_point({'id': 'point-a', 'mapping': {'address': 3}})
        updated = self.store.save_point({'id': 'point-a', 'mapping': {'address': 3}, 'mapping_version': 2})
        self.assertEqual(updated['mapping_version'], 2)
        self.assertEqual(self.store.latest('point-a')['mapping_version'], 1)
        with self.assertRaises(ValueError):
            self.store.save_point({'id': 'point-a', 'unit': 'K'})

    def test_time_quality_pagination_and_rank_downsampling(self):
        rows = [self.reading(str(i), f'2026-10-08T00:{i:02d}:00Z', i, quality='uncertain' if i % 2 else 'good') for i in range(10)]
        self.store.insert_readings(rows)
        page = self.store.readings('point-a', start='2026-10-08T08:02:00+08:00', end='2026-10-08T00:08:00Z', quality='good', limit=2, offset=1)
        self.assertEqual(page['total'], 4)
        self.assertEqual([r['value'] for r in page['items']], [4, 6])
        downsampled = self.store.readings('point-a', downsample=4)
        self.assertEqual([r['value'] for r in downsampled['items']], [0, 3, 6, 9])
        self.assertEqual(downsampled['total'], 10)
        self.assertEqual(normalize_time('2026-10-08T08:00:00+08:00'), '2026-10-08T00:00:00.000000Z')

    def test_profiles_are_immutable_and_versions_are_distinct(self):
        profile = {'profile_id': 'p1', 'schema_version': '1.0', 'version': 1, 'vendor': 'ECM simulated', 'model': 'Test AHU',
                   'firmware_range': '1.x', 'driver_id': 'modbus_tcp', 'verification_status': 'draft', 'verified_at': None,
                   'evidence': [], 'points': [{'id': 'temperature', 'name': 'Temperature', 'unit': 'degC', 'mapping_version': 1,
                                              'mapping': {'function_code': 3, 'address': 0, 'address_base': 0, 'data_type': 'uint16'}}]}
        first = self.store.save_profile(profile)
        self.assertEqual(self.store.save_profile(profile), first)
        with self.assertRaises(ValueError):
            self.store.save_profile(dict(profile, verification_status='tested'))
        self.store.save_profile(dict(profile, version=2, verification_status='tested', verified_at='2026-10-08T02:00:00Z',
                                     evidence=[{'kind': 'simulation', 'reference': 'tests fixture'}]))
        self.assertEqual(len(self.store.profiles()), 2)

    def test_profile_schema_rejects_site_address_and_unsafe_function_code(self):
        from json import loads
        profile = loads((Path(__file__).resolve().parents[1] / 'profiles' / 'examples' / 'simulated_ahu_modbus.json').read_text(encoding='utf-8'))
        with self.assertRaises(ValueError):
            self.store.save_profile(dict(profile, host='192.0.2.1'))
        profile['points'][0]['mapping']['function_code'] = 16
        with self.assertRaises(ValueError):
            self.store.save_profile(profile)

    def test_observation_resolution_records_evidence_and_stable_asset_link(self):
        observation = self.store.save_observation({'device_id': 'MON-a', 'phenomenon': '振动异常', 'evidence': ['照片']})
        resolved = self.store.resolve_observation(observation['id'], {'conclusion': '支架松动，现场已核对', 'evidence': '仪器对照记录'})
        self.assertEqual(resolved['status'], 'resolved')
        self.assertEqual(resolved['evidence'], '仪器对照记录')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM validation_records').fetchone()[0], 1)
        self.store.link_asset({'external_asset_id': 'ASSET-1', 'external_system': 'workbench', 'device_id': 'MON-a'})
        self.store.save_device({'id': 'MON-a', 'name': '已改名'})
        self.assertEqual(self.store.asset_links()[0]['asset_id'], 'ASSET-1')

    def test_consistent_backup_restores_history_and_references(self):
        self.store.insert_readings([self.reading()])
        self.store.link_asset({'asset_id': 'ASSET-1', 'device_id': 'MON-a'})
        path = self.directory / 'saved.sqlite3'
        self.assertEqual(self.store.backup(path)['integrity'], 'ok')
        restored = Store(path)
        try:
            self.assertTrue(restored.integrity()['ok'])
            self.assertEqual(restored.summary()['readings'], 1)
            self.assertEqual(restored.latest('point-a')['observed_at'], self.store.latest('point-a')['observed_at'])
            self.assertEqual(restored.asset_links(), self.store.asset_links())
        finally:
            restored.close()

    def test_nested_operations_rollback_with_outer_transaction(self):
        with self.assertRaises(ValueError):
            with self.store.transaction():
                self.store.save_device({'id': 'MON-rollback', 'name': '回滚'})
                self.store.insert_readings([self.reading()])
                raise ValueError('late error')
        with self.assertRaises(KeyError):
            self.store.device('MON-rollback')
        self.assertEqual(self.store.summary()['readings'], 0)

    def test_capacity_is_atomic_and_duplicate_transmission_does_not_consume_it(self):
        self.assertEqual(self.store.summary()['max_readings'], 100000)
        self.store.set_limits(2)
        self.store.insert_readings([self.reading()])
        response = self.store.insert_readings([self.reading(), self.reading('r2', '2026-10-08T00:01:00Z')])
        self.assertEqual(response, {'imported': 1, 'skipped': 1})
        self.assertEqual(self.store.insert_readings([self.reading(), self.reading('r2', '2026-10-08T00:01:00Z')]), {'imported': 0, 'skipped': 2})
        with self.assertRaisesRegex(ValueError, '整批未写入'):
            self.store.insert_readings([self.reading('r3', '2026-10-08T00:02:00Z'), self.reading('r4', '2026-10-08T00:03:00Z')])
        self.assertEqual(self.store.summary()['readings'], 2)
        self.assertEqual(self.store.latest('point-a')['idempotency_key'], 'r2')

    def test_capacity_can_be_changed_without_deleting_existing_history(self):
        for invalid in (0, -1, True, 1.5, '1000'):
            with self.assertRaises(ValueError):
                self.store.set_limits(invalid)
        self.store.set_limits(1)
        self.store.insert_readings([self.reading()])
        self.store.set_limits(2)
        self.assertEqual(self.store.insert_readings([self.reading('r2', '2026-10-08T00:01:00Z')])['imported'], 1)
        self.store.set_limits(1)
        self.assertEqual(self.store.summary()['readings'], 2)
        with self.assertRaises(ValueError):
            self.store.insert_readings([self.reading('r3')])
        self.assertEqual(self.store.summary()['readings'], 2)


if __name__ == '__main__':
    unittest.main()
