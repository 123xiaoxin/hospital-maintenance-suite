from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from ecm.schema_v02 import migrate_v02
from ecm.storage import SCHEMA, Store
from ecm.topology import Topology


HISTORY_TABLES = ('monitoring_devices', 'data_sources', 'measurement_points', 'point_mappings',
                  'readings', 'observations', 'validation_records', 'device_profiles', 'external_asset_links',
                  'collection_runs', 'audit_log', 'import_previews', 'migration_records', 'legacy_settings', 'ecm_limits')


def history_digest(db):
    rows = {}
    for table in HISTORY_TABLES:
        values = [list(row) for row in db.execute('SELECT * FROM ' + table)]
        rows[table] = sorted(values, key=lambda row: json.dumps(row, ensure_ascii=False, sort_keys=True))
    text = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode()).hexdigest(), {table: len(values) for table, values in rows.items()}


class V02MigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / '.test-temp' / ('v02-migration-' + uuid4().hex)
        self.directory.mkdir(parents=True)
        self.path = self.directory / 'v1.sqlite3'
        self.build_v1_fixture()

    def tearDown(self):
        shutil.rmtree(self.directory)

    def build_v1_fixture(self):
        """A real v1 database before a v2 Store ever opens it, including history."""
        stamp = '2026-10-08T00:00:00.000000Z'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
            db.execute('INSERT INTO schema_versions VALUES(1,?)', (stamp,))
            db.execute('INSERT INTO ecm_limits VALUES(1,100000)')
            db.executemany('INSERT INTO monitoring_devices VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                [('MON-old-a', 'AHU-A', '原机组 A', '医院', 'Manufacturer', 'Model', '1.0', '{"keep":true}', stamp, stamp, 1),
                 ('MON-old-b', 'AHU-B', '原机组 B', '', '', '', '', '{}', stamp, stamp, 0)])
            db.execute('INSERT INTO data_sources VALUES(?,?,?,?,?,?,?,?,?,?)', ('old-source', 'MON-old-a', 'csv', '{"namespace":"old"}', 0, 0, 60, 5, stamp, stamp))
            db.execute('INSERT INTO measurement_points VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                ('old-point', 'MON-old-a', '送风温度', 'temperature', 'degC', 'old-source', '{"user_address":"OLD/1"}', 1, 1, stamp, stamp))
            db.execute('INSERT INTO point_mappings VALUES(?,?,?,?,?)', ('old-point', 1, 'old-source', '{"user_address":"OLD/1"}', stamp))
            db.execute('INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ('old-reading', 'MON-old-a', 'old-point', 18.6, 'degC', '186', 'good', 'csv', stamp, stamp, 1, 'old-source', 'csv-row-1'))
            db.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('old-observation', 'MON-old-a', '温度偏差', '传感器', '核对已恢复', 'resolved', stamp, stamp, stamp, '{"evidence":["仪表核对"]}'))
            profile = json.dumps({'id': 'old-profile', 'version': 1, 'driver_id': 'csv', 'points': []}, sort_keys=True)
            db.execute('INSERT INTO device_profiles VALUES(?,?,?,?,?,?,?,?)',
                ('old-profile', 1, 1, 'csv', 'tested', profile, hashlib.sha256(profile.encode()).hexdigest(), stamp))
            db.execute('INSERT INTO validation_records VALUES(?,?,?,?,?,?,?,?,?,?)',
                ('old-validation', 'old-observation', 'MON-old-a', 'old-point', 'old-profile', 1, '["仪表核对"]', '核对一致', stamp, stamp))
            db.execute('INSERT INTO external_asset_links VALUES(?,?,?,?,?)', ('workbench', 'asset-original', 'MON-old-a', '{"keep":"link"}', stamp))
            db.execute('INSERT INTO collection_runs VALUES(?,?,?,?,?,?,?)', ('old-run', 'old-source', stamp, stamp, 'completed', '', 1))
            db.execute('INSERT INTO audit_log(action,entity_type,entity_id,payload,created_at) VALUES(?,?,?,?,?)', ('fixture', 'device', 'MON-old-a', '{"keep":"audit"}', stamp))
            db.execute('INSERT INTO import_previews VALUES(?,?,?,?,?,?)', ('old-preview', '{}', '{}', stamp, None, None))
            db.execute('INSERT INTO migration_records VALUES(?,?,?,?)', ('old-workbench', 'hash-original', '{"keep":true}', stamp))
            db.execute('INSERT INTO legacy_settings VALUES(?,?)', ('old-workbench', '{"keep":"settings"}'))

    def test_true_v1_migration_preserves_counts_hashes_and_historical_references(self):
        with closing(sqlite3.connect(self.path)) as db:
            before = history_digest(db)
        with Store(self.path) as store:
            self.assertEqual(history_digest(store.db), before)
            self.assertEqual([r[0] for r in store.db.execute('SELECT version FROM schema_versions ORDER BY version')], [1, 2, 3])
            topology = Topology(store)
            self.assertEqual(len(topology.nodes('equipment')), 2)
            self.assertEqual(len(topology.nodes('point')), 1)
            self.assertEqual(topology.nodes('controller'), [])
            self.assertEqual(topology.nodes('gateway'), [])
            self.assertEqual(topology.relationships()[0]['relation_type'], 'has_point')
            self.assertEqual(store.readings('old-point')['total'], 1)
            self.assertEqual(store.latest('old-point')['value'], 18.6)
            self.assertEqual(store.observations()[0]['id'], 'old-observation')
            self.assertEqual(store.asset_links()[0]['asset_id'], 'asset-original')
            self.assertTrue(store.integrity()['ok'])

    def test_repeat_schema_application_and_restart_are_idempotent(self):
        with Store(self.path) as store:
            first = Topology(store).topology()
            before = history_digest(store.db)
            migrate_v02(store)
            self.assertEqual(Topology(store).topology(), first)
            self.assertEqual(history_digest(store.db), before)
        with Store(self.path) as store:
            self.assertEqual(Topology(store).topology(), first)
            self.assertEqual(history_digest(store.db), before)

    def test_migration_failure_rolls_back_all_v2_tables_and_can_retry(self):
        with closing(sqlite3.connect(self.path)) as db:
            before = history_digest(db)
        with patch.object(Topology, '_write_node', side_effect=ValueError('injected migration failure')):
            with self.assertRaisesRegex(ValueError, 'injected'):
                Store(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(history_digest(db), before)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM schema_versions WHERE version=2').fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name='topology_nodes'").fetchall(), [])
        with Store(self.path) as store:
            self.assertEqual(len(Topology(store).nodes()), 3)
            self.assertTrue(store.integrity()['ok'])

    def test_new_v1_api_assets_project_later_with_history_untouched(self):
        with Store(self.path) as store:
            store.save_device({'id': 'later-device', 'name': '后来导入设备'})
            before = history_digest(store.db)
            topology = Topology(store)
            topology.topology()
            self.assertEqual(len(topology.nodes('equipment')), 3)
            self.assertEqual(history_digest(store.db), before)
            topology.topology()
            self.assertEqual(history_digest(store.db), before)

    def test_v2_backup_recovers_topology_and_all_original_history(self):
        with Store(self.path) as store:
            expected = history_digest(store.db)
            nodes = Topology(store).nodes()
            target = self.directory / 'backup.sqlite3'
            store.backup(target)
        with Store(target) as recovered:
            self.assertEqual(history_digest(recovered.db), expected)
            self.assertEqual(Topology(recovered).nodes(), nodes)
            self.assertTrue(recovered.integrity()['ok'])


if __name__ == '__main__':
    unittest.main()
