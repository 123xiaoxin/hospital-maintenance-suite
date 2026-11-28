from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import unittest
from uuid import uuid4

from ecm.migration import migrate_legacy
from ecm.storage import Store


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / '.test-temp' / ('migration-' + uuid4().hex)
        self.directory.mkdir(parents=True)
        self.old_path, self.new_path = self.directory / 'old.sqlite3', self.directory / 'ecm.sqlite3'
        self.build_fixture()
        self.store = Store(self.new_path)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.directory)

    def build_fixture(self):
        with closing(sqlite3.connect(self.old_path)) as db, db:
            db.executescript('''
                CREATE TABLE workbench_state(id INTEGER PRIMARY KEY,revision INTEGER,payload TEXT);
                CREATE TABLE measurements(device_id TEXT,timestamp TEXT,point TEXT,value REAL,unit TEXT,source TEXT,PRIMARY KEY(device_id,timestamp,point));
                CREATE TABLE field_notes(id TEXT PRIMARY KEY,device_id TEXT,phenomenon TEXT,hypothesis TEXT,conclusion TEXT,status TEXT,created_at TEXT,resolved_at TEXT);
                CREATE TABLE field_settings(id INTEGER PRIMARY KEY,payload TEXT);
                CREATE TABLE unrelated_orders(id TEXT PRIMARY KEY,status TEXT);
            ''')
            devices = [{'id': 'asset-original-a', 'name': '同名设备', 'code': 'AHU-A'}, {'id': 'asset-original-b', 'name': '同名设备', 'code': 'AHU-B'}]
            db.execute('INSERT INTO workbench_state VALUES(1,7,?)', (json.dumps({'devices': devices, 'orders': [{'id': 'order-1'}]}),))
            db.executemany('INSERT INTO measurements VALUES(?,?,?,?,?,?)', [('asset-original-a', '2026-10-08T10:00:00+08:00', '温度', 18, 'degC', 'csv'), ('asset-original-a', '2026-10-08T02:01:00Z', '温度', 18, 'degC', 'csv'), ('asset-original-b', '2026-10-08T02:00:00Z', '湿度', 50, '%', 'csv')])
            db.executemany('INSERT INTO field_notes VALUES(?,?,?,?,?,?,?,?)', [('note-1', 'asset-original-a', '异响', '支架', '', 'pending', '2026-10-08T02:00:00Z', ''), ('note-2', 'asset-original-b', '偏差', '传感器', '与仪表核对一致', 'resolved', '2026-10-08T02:00:00Z', '2026-10-08T02:03:00Z')])
            db.execute('INSERT INTO field_settings VALUES(1,?)', (json.dumps({'method': 'export', 'software': '楼控原系统'}),))
            db.execute("INSERT INTO unrelated_orders VALUES('order-1','pending')")

    def test_real_history_migrates_stable_ids_counts_hashes_and_evidence(self):
        before = hashlib.sha256(self.old_path.read_bytes()).hexdigest()
        report = migrate_legacy(self.old_path, self.store)
        self.assertEqual(report['expected'], {'devices': 2, 'readings': 3, 'observations': 2})
        self.assertEqual(report['imported'], {'readings': 3, 'observations': 2})
        self.assertEqual(hashlib.sha256(self.old_path.read_bytes()).hexdigest(), before)
        self.assertNotEqual(report['device_id_mapping']['asset-original-a'], report['device_id_mapping']['asset-original-b'])
        self.assertTrue(all(identifier.startswith('MON-') for identifier in report['device_id_mapping'].values()))
        self.assertEqual({link['asset_id'] for link in self.store.asset_links()}, {'asset-original-a', 'asset-original-b'})
        self.assertEqual(self.store.summary()['readings'], 3)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM validation_records').fetchone()[0], 1)
        self.assertEqual(json.loads(self.store.db.execute('SELECT payload FROM legacy_settings').fetchone()[0])['method'], 'export')
        self.assertTrue(report['integrity']['ok'])
        self.assertEqual(len(report['normalized_readings_sha256']), 64)

    def test_repeat_is_idempotent_and_old_unrelated_data_unchanged(self):
        first = migrate_legacy(self.old_path, self.store)
        second = migrate_legacy(self.old_path, self.store)
        self.assertEqual(second['imported'], {'readings': 0, 'observations': 0})
        self.assertEqual(second['skipped'], {'readings': 3, 'observations': 2})
        self.assertEqual(first['normalized_readings_sha256'], second['normalized_readings_sha256'])
        self.assertEqual(self.store.summary()['devices'], 2)
        with closing(sqlite3.connect(self.old_path.as_uri() + '?mode=ro', uri=True)) as db:
            self.assertEqual(db.execute('SELECT * FROM unrelated_orders').fetchone(), ('order-1', 'pending'))
            self.assertEqual(db.execute('SELECT revision FROM workbench_state').fetchone()[0], 7)

    def test_invalid_reference_rolls_back_all_new_entities(self):
        with closing(sqlite3.connect(self.old_path)) as db, db:
            db.execute("UPDATE measurements SET device_id='missing-stable-id' WHERE point='湿度'")
        with self.assertRaises(ValueError):
            migrate_legacy(self.old_path, self.store)
        self.assertEqual(self.store.summary()['devices'], 0)
        self.assertEqual(self.store.summary()['readings'], 0)
        self.assertEqual(self.store.asset_links(), [])

    def test_source_equal_target_rejected_before_any_schema_mutation(self):
        before = hashlib.sha256(self.old_path.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            migrate_legacy(self.old_path, self.old_path)
        self.assertEqual(hashlib.sha256(self.old_path.read_bytes()).hexdigest(), before)

    def test_changed_retransmission_conflicts_without_partial_import(self):
        migrate_legacy(self.old_path, self.store)
        with closing(sqlite3.connect(self.old_path)) as db, db:
            db.execute("UPDATE measurements SET value=99 WHERE point='温度' AND timestamp='2026-10-08T10:00:00+08:00'")
        with self.assertRaises(ValueError):
            migrate_legacy(self.old_path, self.store)
        self.assertEqual(self.store.summary()['readings'], 3)

    def test_repeat_preserves_ecm_resolution_of_migrated_pending_note(self):
        migrate_legacy(self.old_path, self.store)
        note = next(n for n in self.store.observations() if n['status'] == 'pending')
        self.store.resolve_observation(note['id'], {'conclusion': 'ECM中现场已复核', 'evidence': '现场记录'})
        report = migrate_legacy(self.old_path, self.store)
        updated = self.store._one('observations', note['id'])
        self.assertEqual(updated['conclusion'], 'ECM中现场已复核')
        self.assertEqual(updated['status'], 'resolved')
        self.assertEqual(report['skipped']['observations'], 2)

    def test_copy_of_same_legacy_source_does_not_duplicate_record_identity(self):
        migrate_legacy(self.old_path, self.store)
        copied_path = self.directory / 'copy.sqlite3'
        shutil.copy2(self.old_path, copied_path)
        report = migrate_legacy(copied_path, self.store)
        self.assertEqual(report['imported']['readings'], 0)
        self.assertEqual(self.store.summary()['readings'], 3)


if __name__ == '__main__':
    unittest.main()
