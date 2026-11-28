"""Actual SQLite/collector flows across imports, human review and recovery.

Only invented uploaded files and in-process simulation are used. No industrial
endpoint is configured, no original running service or database is touched.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest

from ecm.collector import Collector
from ecm.honeywell.simulation import SiteRuntime
from ecm.multivendor.importers import ImportValidationError, parse_kepware
from ecm.multivendor.service import Imports, attach_import
from ecm.semantics import Semantics, point_contract, reading_contract
from ecm.server import Handler
from ecm.storage import SCHEMA, Store
from ecm.topology import Topology
from ecm.v02_api import detail

ROOT = Path(__file__).resolve().parents[1]
STAMP = '2026-10-09T00:00:00.000000Z'


def fixture_config(adapter='kepware_csv', namespace='test:import-flow'):
    filename = 'kepware-simulated.csv' if adapter == 'kepware_csv' else 'wincc-simulated.csv'
    return {'source_key': namespace, 'file_name': filename, 'simulated': True,
            'content': (ROOT / 'examples/multivendor' / filename).read_text(encoding='utf-8')}


def zero_config(namespace='test:zero-flow'):
    return {'source_key': namespace, 'content':
            'Tag Name,Address,Data Type\nBoolState,M1.1,Boolean\nZeroFloat,VD104,Float\nWord,VW200,Word\n',
            'context': {'channel': 'SimChannel', 'controller': 'SimPLC', 'equipment': 'SimAHU'}}


def table_rows(db, table):
    return sorted([list(r) for r in db.execute('SELECT * FROM ' + table)], key=lambda row: json.dumps(row, sort_keys=True))


def all_data_digest(db):
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    data = {table: table_rows(db, table) for table in tables}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


class MultivendorFlowTests(unittest.TestCase):
    def setUp(self):
        temporary_root = ROOT / '.test-temp'
        temporary_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='multivendor-flow-', dir=temporary_root)
        self.path = Path(self.temp.name) / 'ecm.sqlite3'
        self.store = Store(self.path)
        self.imports = Imports(self.store)
        self.topology = Topology(self.store)
        self.runtime = SiteRuntime(str(self.path))
        self.collector = Collector(self.path)
        self.handler = SimpleNamespace(server=SimpleNamespace(simulation=self.runtime))
        self.handler.freshness = lambda store, point, reading: Handler.freshness(self.handler, store, point, reading)

    def tearDown(self):
        self.collector.stop()
        self.store.close()
        self.temp.cleanup()

    def adopt(self, config=None, adapter='kepware_csv', confirm=False):
        preview = self.imports.preview(adapter, config or fixture_config(adapter))
        committed = self.imports.commit({'batch_id': preview['batch_id'], 'confirm_relationships': confirm})
        return preview, committed

    def start_imported(self, config=None, adapter='kepware_csv', site='test-imported-tags'):
        preview, committed = self.adopt(config=config, adapter=adapter)
        attached = attach_import(self.store, {'batch_id': preview['batch_id'], 'site_id': site, 'authorized': True})
        self.runtime.start(site)
        return preview, committed, attached

    def collect(self, committed):
        self.collector.run_once(source_ids=set(committed['source_ids']))

    def bind(self, point, status='REVIEWED', **changes):
        body = {'status': status, 'expected_mapping_version': point['mapping_version'],
                'semantic_key': 'lab_temperature', 'quantity': 'temperature', 'unit': 'degC',
                'reviewer': '隔离样例审核者', 'evidence': [{'kind': 'laboratory_manual_binding', 'reference': 'simulated-review-01'}]}
        body.update(changes)
        return Semantics(self.store).bind(point['id'], body)

    def test_preview_commit_history_and_repeat_are_transactional_and_idempotent(self):
        config = fixture_config()
        direct = parse_kepware(config)
        preview = self.imports.preview('kepware_csv', config)
        self.assertEqual(preview['points'], direct['points'])
        self.assertEqual(self.store.devices(), [])
        self.assertEqual(self.store.points(), [])
        self.assertEqual(self.imports.list()[0]['status'], 'PREVIEW')
        self.assertEqual(self.imports.list()[0]['file_hash'], hashlib.sha256(config['content'].encode()).hexdigest())
        self.assertEqual(self.imports.list()[0]['file_name'], 'kepware-simulated.csv')
        committed = self.imports.commit({'batch_id': preview['batch_id']})
        self.assertEqual((committed['devices_added'], committed['points_added']), (2, 6))
        self.assertEqual(self.imports.list()[0]['status'], 'COMMITTED')
        self.assertEqual(len(self.store.sources()), 2)
        self.assertTrue(all(not s['authorized'] and not s['enabled'] and s['driver_id'] == 'csv' for s in self.store.sources()))
        self.assertTrue(all(r['confirmation_status'] == 'unconfirmed' for r in self.topology.relationships()))
        repeats = self.imports.commit({'batch_id': preview['batch_id']})
        self.assertTrue(repeats['already_adopted'])
        self.assertEqual(repeats['points_added'], 0)
        second, adopted = self.adopt(config)
        self.assertNotEqual(second['batch_id'], preview['batch_id'])
        self.assertEqual((adopted['devices_added'], adopted['points_added'], adopted['relationships_added']), (0, 0, 0))
        self.assertEqual(len(self.imports.list()), 2)
        self.assertEqual(len(self.store.points()), 6)
        self.assertTrue(self.store.integrity()['ok'])

    def test_confirmation_does_not_promote_unknown_point_semantics(self):
        _, committed = self.adopt(confirm=True)
        self.assertTrue(all(r['confirmation_status'] == 'confirmed' for r in self.topology.relationships()))
        for identifier in committed['point_ids']:
            point = self.store.point(identifier)
            self.assertEqual((point['quantity'], point['unit'], point_contract(point)['semantic_status']), ('unknown', '', 'UNVERIFIED'))
            self.assertEqual(Semantics(self.store).history(identifier)[0]['status'], 'UNVERIFIED')
        equipment = next(n for n in self.topology.nodes('equipment'))
        states = detail(self.handler, self.store, self.topology, equipment['id'])['states']
        self.assertFalse(states['online'])
        self.assertFalse(states['condition_valid'])

    def test_imported_original_fields_and_native_addresses_survive_commit_and_restart(self):
        preview, _ = self.adopt(adapter='wincc_csv', config=fixture_config('wincc_csv'))
        expected = {p['mapping']['native_tag']: p['mapping'] for p in self.store.points()}
        self.store.close()
        self.store = Store(self.path)
        self.imports = Imports(self.store)
        self.topology = Topology(self.store)
        actual = {p['mapping']['native_tag']: p['mapping'] for p in self.store.points()}
        self.assertEqual(actual, expected)
        mapping = actual['LabFloat100_B2']
        self.assertEqual(mapping['full_item_id'], 'SimChannel2.SimPLC2.LabUnitB.LabFloat100')
        self.assertEqual(mapping['imported_fields']['Binding Evidence'], '仅样例配置不代表现场已验证')
        evidence = self.topology.discovery_batches()[0]['raw_evidence']
        self.assertEqual(evidence['original_rows'], preview['raw_evidence']['original_rows'])
        self.assertEqual(self.imports.list()[0]['status'], 'COMMITTED')

    def test_same_names_in_different_sources_and_importers_never_merge(self):
        _, first = self.adopt(fixture_config(namespace='test:source-a'))
        _, second = self.adopt(fixture_config(namespace='test:source-b'))
        _, third = self.adopt(fixture_config('wincc_csv', namespace='test:source-wincc'), adapter='wincc_csv')
        self.assertEqual(len(self.store.devices()), 6)
        self.assertEqual(len(self.store.points()), 18)
        self.assertFalse(set(first['device_ids']) & set(second['device_ids']))
        self.assertFalse(set(first['point_ids']) & set(second['point_ids']))
        self.assertFalse(set(first['point_ids']) & set(third['point_ids']))
        self.assertEqual(sum(d['name'] == 'LabUnitA' for d in self.store.devices()), 3)

    def test_invalid_preview_and_failed_commit_do_not_partially_create_devices_or_points(self):
        with self.assertRaises(ImportValidationError):
            self.imports.preview('kepware_csv', {'source_key': 'test:invalid', 'content': 'Tag Name\nX\n'})
        self.assertEqual(self.imports.list(), [])
        self.assertEqual(self.topology.discovery_batches(), [])
        config = zero_config()
        self.adopt(config)
        original_points = self.store.points()
        original_devices = self.store.devices()
        changed = dict(config, content=config['content'].replace('BoolState,M1.1', 'BoolState,M2.1'))
        conflict = self.imports.preview('kepware_csv', changed)
        with self.assertRaisesRegex(ValueError, '冲突'):
            self.imports.commit({'batch_id': conflict['batch_id']})
        self.assertEqual(self.store.points(), original_points)
        self.assertEqual(self.store.devices(), original_devices)
        self.assertEqual(self.store.db.execute('SELECT status FROM source_imports WHERE id=?', (conflict['batch_id'],)).fetchone()[0], 'PREVIEW')
        self.assertIsNone(self.store.db.execute('SELECT adopted_at FROM discovery_batches WHERE id=?', (conflict['batch_id'],)).fetchone()[0])

    def test_local_simulation_authorization_and_false_zero_readings_are_real_rows(self):
        preview, committed = self.adopt(zero_config())
        initial_sources = self.store.sources()
        with self.assertRaisesRegex(ValueError, '授权'):
            attach_import(self.store, {'batch_id': preview['batch_id']})
        self.assertEqual(self.store.sources(), initial_sources)
        site = 'test-zero-readings'
        attach_import(self.store, {'batch_id': preview['batch_id'], 'site_id': site, 'authorized': True})
        self.runtime.start(site)
        self.collect(committed)
        points = {p['mapping']['native_tag']: p for p in self.store.points()}
        rows = {tag: reading_contract(self.store, self.store.latest(p['id'])) for tag, p in points.items()}
        self.assertEqual(rows['BoolState']['value'], 0)
        self.assertIs(rows['BoolState']['raw_value'], False)
        self.assertEqual(rows['ZeroFloat']['value'], 0.0)
        self.assertEqual(rows['Word']['value'], 0)
        self.assertTrue(all(r['quality'] == 'good' and r['sample_origin'] == 'SIMULATED' for r in rows.values()))
        self.assertTrue(all(r['source_timestamp'] is None and r['semantic_status'] == 'UNVERIFIED' and r['unit'] == '' for r in rows.values()))
        first_ids = {row['id'] for row in rows.values()}
        self.collect(committed)
        self.assertEqual(self.store.summary()['readings'], 6)
        self.assertFalse(first_ids & {self.store.latest(p['id'])['id'] for p in points.values()})

    def test_wincc_original_unsigned_types_are_read_without_claiming_physical_units(self):
        _, committed, _ = self.start_imported(config=fixture_config('wincc_csv'), adapter='wincc_csv')
        self.collect(committed)
        points = self.store.points()
        self.assertEqual(len(points), 6)
        rows = [reading_contract(self.store, self.store.latest(p['id'])) for p in points]
        self.assertTrue(all(r['quality'] == 'good' for r in rows), rows)
        unsigned = [r for r in rows if r['raw_type'] == 'Unsigned16']
        self.assertEqual(len(unsigned), 2)
        self.assertTrue(all(r['value'] == 0 and r['unit'] == '' for r in unsigned))
        self.assertTrue(all(r['semantic_status'] == 'UNVERIFIED' for r in rows))

    def test_pause_stales_the_current_view_without_overwriting_history_then_resumes(self):
        _, committed, attached = self.start_imported(config=zero_config())
        self.collect(committed)
        point = self.store.points()[0]
        stored_before = self.store.readings(point['id'])['items']
        count_before = self.store.summary()['readings']
        self.runtime.stop(attached['site_id'])
        current = self.handler.freshness(self.store, point, self.store.latest(point['id']))
        self.assertEqual(current['quality'], 'stale')
        self.assertEqual(current['stored_quality'], 'good')
        with self.assertRaises(ValueError):
            self.collect(committed)
        self.assertEqual(self.store.summary()['readings'], count_before)
        self.assertEqual(self.store.readings(point['id'])['items'], stored_before)
        self.runtime.start(attached['site_id'])
        self.collect(committed)
        current = self.handler.freshness(self.store, point, self.store.latest(point['id']))
        self.assertEqual(current['quality'], 'good')
        self.assertEqual(self.store.summary()['readings'], count_before * 2)

    def test_periodic_collector_keeps_running_while_simulation_is_paused_and_restored(self):
        _, committed, attached = self.start_imported(config=zero_config())
        for source_id in committed['source_ids']:
            self.store.save_source(dict(self.store.source(source_id), interval_seconds=.05))
        self.collector.start()
        deadline = time.monotonic() + 3
        while self.store.summary()['readings'] < 3 and time.monotonic() < deadline:
            time.sleep(.03)
        self.assertGreaterEqual(self.store.summary()['readings'], 3)
        self.runtime.stop(attached['site_id'])
        time.sleep(.3)
        paused_count = self.store.summary()['readings']
        time.sleep(.35)
        self.assertEqual(self.store.summary()['readings'], paused_count)
        self.assertTrue(self.collector.status()['running'])
        self.runtime.start(attached['site_id'])
        deadline = time.monotonic() + 3
        while self.store.summary()['readings'] == paused_count and time.monotonic() < deadline:
            time.sleep(.03)
        self.collector.stop()
        self.assertGreater(self.store.summary()['readings'], paused_count)
        self.assertFalse(self.collector.status()['running'])
        self.assertEqual(self.collector.status()['error'], '')
        self.assertIsNone(self.store.db.execute('SELECT * FROM ecm_collector_lease').fetchone())

    def test_semantic_review_creates_versions_preserves_zero_false_history_and_requires_evidence(self):
        _, committed, _ = self.start_imported(config=zero_config())
        self.collect(committed)
        points = {p['mapping']['native_tag']: p for p in self.store.points()}
        point = points['ZeroFloat']
        old_rows = self.store.readings(point['id'])['items']
        old_metadata = table_rows(self.store.db, 'reading_metadata')
        old_mapping = self.store.db.execute('SELECT mapping FROM point_mappings WHERE point_id=? AND version=1', (point['id'],)).fetchone()[0]
        with self.assertRaisesRegex(ValueError, '证据'):
            self.bind(point, evidence=[])
        self.assertEqual(self.store.point(point['id'])['mapping_version'], 1)
        reviewed = self.bind(point)
        self.assertEqual((reviewed['mapping_version'], reviewed['semantic_status'], reviewed['unit']), (2, 'REVIEWED', 'degC'))
        verified = self.bind(reviewed, 'VERIFIED', evidence=[{'reference': 'independent-laboratory-check', 'simulated': True}])
        self.assertEqual((verified['mapping_version'], verified['semantic_status']), (3, 'VERIFIED'))
        self.assertEqual([h['status'] for h in Semantics(self.store).history(point['id'])], ['UNVERIFIED', 'REVIEWED', 'VERIFIED'])
        self.assertEqual(self.store.db.execute('SELECT mapping FROM point_mappings WHERE point_id=? AND version=1', (point['id'],)).fetchone()[0], old_mapping)
        self.assertEqual(self.store.readings(point['id'])['items'], old_rows)
        self.assertEqual(table_rows(self.store.db, 'reading_metadata'), old_metadata)
        self.assertIs(self.store.latest(points['BoolState']['id'])['raw_value'], False)
        self.collect(committed)
        current = reading_contract(self.store, self.store.latest(point['id']))
        self.assertEqual((current['value'], current['unit'], current['mapping_version'], current['semantic_status']), (0, 'degC', 3, 'VERIFIED'))
        historical = reading_contract(self.store, self.store.readings(point['id'])['items'][0])
        self.assertEqual((historical['unit'], historical['semantic_status']), ('', 'UNVERIFIED'))

    def test_reviewed_mapping_survives_reimport_before_and_after_simulation_attachment(self):
        config = zero_config()
        preview, committed = self.adopt(config)
        point = next(p for p in self.store.points() if p['mapping']['native_tag'] == 'ZeroFloat')
        bound = self.bind(point, 'VERIFIED')
        _, repeated = self.adopt(config)
        self.assertEqual(repeated['points_added'], 0)
        self.assertEqual(self.store.point(point['id']), {key: value for key, value in bound.items() if key in point})
        attach_import(self.store, {'batch_id': preview['batch_id'], 'site_id': 'test-reviewed-reimport', 'authorized': True})
        source_before = self.store.sources()
        _, repeated_after = self.adopt(config)
        self.assertEqual(repeated_after['points_added'], 0)
        self.assertEqual(self.store.sources(), source_before)
        current = self.store.point(point['id'])
        self.assertEqual((current['mapping_version'], current['mapping']['semantic_status'], current['unit']), (2, 'VERIFIED', 'degC'))

    def test_ordinary_point_save_cannot_bypass_or_reuse_semantic_approval(self):
        self.adopt(zero_config())
        point = self.store.points()[0]
        for forged in ({'semantic_status': 'VERIFIED'}, {'semantic_status': 'REVIEWED'},
                       {'semantic_status': 'UNKNOWN'}):
            with self.subTest(forged=forged), self.assertRaises(ValueError):
                self.store.save_point(dict(point, mapping=dict(point['mapping'], **forged), mapping_version=2))
        bound = self.bind(point, 'VERIFIED')
        current = self.store.point(point['id'])
        renamed = self.store.save_point(dict(current, name='已审核测点新显示名'))
        self.assertEqual(renamed['mapping'], current['mapping'])
        with self.assertRaisesRegex(ValueError, '撤销'):
            self.store.save_point(dict(current, mapping_version=3,
                                      mapping=dict(current['mapping'], native_address='VD9999')))
        self.assertEqual(self.store.point(point['id'])['mapping_version'], bound['mapping_version'])

    def test_semantic_revocation_keeps_verified_history_and_requires_fresh_review(self):
        _, committed, _ = self.start_imported(config=zero_config())
        point = next(p for p in self.store.points() if p['mapping']['native_tag'] == 'ZeroFloat')
        verified = self.bind(point, 'VERIFIED')
        self.collect(committed)
        old = reading_contract(self.store, self.store.latest(point['id']))
        revoked = self.bind(verified, 'UNVERIFIED')
        self.assertEqual((revoked['mapping_version'], revoked['unit'], revoked['semantic_status']), (3, '', 'UNVERIFIED'))
        self.assertEqual(reading_contract(self.store, self.store.latest(point['id'])), old)
        self.collect(committed)
        new = reading_contract(self.store, self.store.latest(point['id']))
        self.assertEqual((new['unit'], new['semantic_status']), ('', 'UNVERIFIED'))
        self.assertEqual(old['semantic_status'], 'VERIFIED')

    def test_repeated_reading_cannot_replace_or_conflict_with_original_source_time(self):
        _, committed, _ = self.start_imported(config=zero_config())
        self.collect(committed)
        point = self.store.points()[0]
        original = self.store.latest(point['id'])
        self.assertEqual(self.store.insert_readings([dict(original, source_timestamp=None)])['skipped'], 1)
        before = self.store.summary()['readings']
        with self.assertRaisesRegex(ValueError, '元数据'):
            self.store.insert_readings([dict(original, source_timestamp='2026-10-09T00:00:00Z')])
        with self.assertRaises(ValueError):
            self.store.insert_readings([dict(original, source_timestamp='2026-10-09T00:00:00')])
        self.assertEqual(self.store.summary()['readings'], before)
        self.assertIsNone(reading_contract(self.store, self.store.latest(point['id']))['source_timestamp'])

    def test_a_verified_current_mapping_does_not_reinterpret_last_unverified_sample(self):
        _, committed, _ = self.start_imported(config=zero_config())
        self.collect(committed)
        point = next(p for p in self.store.points() if p['mapping']['native_tag'] == 'ZeroFloat')
        self.bind(point, 'VERIFIED')
        equipment = next(n for n in self.topology.nodes('equipment') if n['device_id'] == point['device_id'])
        snapshot = detail(self.handler, self.store, self.topology, equipment['id'])
        self.assertTrue(snapshot['states']['raw_data_available'])
        self.assertFalse(snapshot['states']['condition_valid'])
        self.collect(committed)
        snapshot = detail(self.handler, self.store, self.topology, equipment['id'])
        self.assertTrue(snapshot['states']['condition_valid'])

    def test_backup_restores_nonempty_import_history_semantics_and_readings(self):
        _, committed, _ = self.start_imported(config=zero_config())
        self.collect(committed)
        point = next(p for p in self.store.points() if p['mapping']['native_tag'] == 'ZeroFloat')
        self.bind(point, 'VERIFIED')
        self.collect(committed)
        expected = all_data_digest(self.store.db)
        backup = Path(self.temp.name) / 'backup.sqlite3'
        self.store.backup(backup)
        # Backup is itself audited; the snapshot precedes that successful audit.
        with Store(backup) as recovered:
            self.assertEqual(all_data_digest(recovered.db), expected)
            self.assertEqual(recovered.summary()['readings'], 6)
            self.assertEqual(len(Imports(recovered).list()), 1)
            self.assertEqual(recovered.point(point['id'])['mapping_version'], 2)
            self.assertEqual([h['status'] for h in Semantics(recovered).history(point['id'])], ['UNVERIFIED', 'VERIFIED'])
            self.assertTrue(recovered.integrity()['ok'])


class MultivendorLegacyMigrationFlowTests(unittest.TestCase):
    def test_true_v1_rows_survive_additive_migration_import_and_database_reopen(self):
        temporary_root = ROOT / '.test-temp'
        temporary_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='multivendor-v1-upgrade-', dir=temporary_root) as temp:
            path = Path(temp) / 'v1.sqlite3'
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(SCHEMA)
                db.execute('INSERT INTO schema_versions VALUES(1,?)', (STAMP,))
                db.execute('INSERT INTO ecm_limits VALUES(1,100000)')
                db.execute('INSERT INTO monitoring_devices VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           ('old-device', 'old-code', '原有维保机组', '原位置', '', '', '', '{"keep":true}', STAMP, STAMP, 1))
                db.execute('INSERT INTO data_sources VALUES(?,?,?,?,?,?,?,?,?,?)',
                           ('old-source', 'old-device', 'csv', '{"keep":"legacy-source"}', 0, 0, 60, 5, STAMP, STAMP))
                db.execute('INSERT INTO measurement_points VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           ('old-point', 'old-device', '原状态', 'state', 'state', 'old-source', '{"user_address":"legacy/point"}', 1, 1, STAMP, STAMP))
                db.execute('INSERT INTO point_mappings VALUES(?,?,?,?,?)',
                           ('old-point', 1, 'old-source', '{"user_address":"legacy/point"}', STAMP))
                db.execute('INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           ('old-reading', 'old-device', 'old-point', 0, 'state', 'false', 'good', 'csv', STAMP, STAMP, 1, 'old-source', 'legacy-row'))
                db.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?)',
                           ('old-observation', 'old-device', '原观察', '', '原结论', 'resolved', STAMP, STAMP, STAMP, '{"evidence":["original"]}'))
                db.execute('INSERT INTO external_asset_links VALUES(?,?,?,?,?)',
                           ('workbench', 'original-asset', 'old-device', '{"keep":"link"}', STAMP))
                legacy_tables = ('monitoring_devices', 'data_sources', 'measurement_points', 'point_mappings', 'readings', 'observations', 'external_asset_links')
                before = {table: table_rows(db, table) for table in legacy_tables}
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='topology_nodes'").fetchone())
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='point_semantics'").fetchone())
            with Store(path) as store:
                self.assertEqual([r[0] for r in store.db.execute('SELECT version FROM schema_versions ORDER BY version')], [1, 2, 3])
                self.assertEqual({table: table_rows(store.db, table) for table in legacy_tables}, before)
                imported = Imports(store)
                preview = imported.preview('kepware_csv', fixture_config(namespace='test:after-upgrade'))
                imported.commit({'batch_id': preview['batch_id']})
                self.assertEqual(store.summary()['devices'], 3)
                self.assertIs(store.latest('old-point')['raw_value'], False)
                self.assertEqual(store.readings('old-point')['total'], 1)
                self.assertEqual(store.asset_links()[0]['asset_id'], 'original-asset')
                self.assertTrue(store.integrity()['ok'])
            with Store(path) as reopened:
                for table, expected in before.items():
                    with self.subTest(table=table):
                        rows = table_rows(reopened.db, table)
                        self.assertTrue(all(row in rows for row in expected))
                self.assertEqual(reopened.summary()['points'], 7)
                self.assertIs(reopened.latest('old-point')['raw_value'], False)
                self.assertEqual(len(Imports(reopened).list()), 1)
                self.assertTrue(reopened.integrity()['ok'])


if __name__ == '__main__':
    unittest.main()
