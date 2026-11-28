from copy import deepcopy
from pathlib import Path
import shutil
import unittest
from uuid import uuid4

from ecm.storage import Store
from ecm.topology import Topology


def fixture(mode='simulation'):
    records = [
        {'external_id': 'gw', 'kind': 'gateway', 'name': 'BNA-2CS'},
        {'external_id': 'channel-1', 'kind': 'channel', 'name': 'Channel 1'},
        {'external_id': 'ctrl-a', 'kind': 'controller', 'name': '控制器 A'},
        {'external_id': 'ctrl-b', 'kind': 'controller', 'name': '控制器 B'},
        {'external_id': 'ahu-a', 'kind': 'equipment', 'name': '手术室机组'},
        {'external_id': 'ahu-b', 'kind': 'equipment', 'name': '手术室机组'},
        {'external_id': 'temperature-a', 'kind': 'point', 'name': '送风温度'},
        {'external_id': 'pending', 'kind': 'controller', 'name': '待识别'},
    ]
    for record in records:
        record.update(protocol='simulation' if mode == 'simulation' else 'offline',
                      identification_status='unknown' if record['external_id'] == 'pending' else 'identified',
                      evidence=[{'source': 'test-fixture', 'external_id': record['external_id']}],
                      metadata={'site_id': 'test-site', 'equipment_id': record['external_id']})
    relationships = [
        ('gw', 'channel-1', 'contains', 'unconfirmed'),
        ('channel-1', 'ctrl-a', 'connected_to', 'unconfirmed'),
        ('ctrl-a', 'ahu-a', 'controls', 'unconfirmed'),
        ('ctrl-a', 'ahu-b', 'controls', 'unconfirmed'),
        ('ctrl-b', 'ahu-a', 'controls', 'unconfirmed'),
        ('ctrl-b', 'ahu-b', 'controls', 'unknown'),
        ('pending', 'ahu-b', 'controls', 'unknown'),
    ]
    return {'source_key': 'fixture:' + mode, 'provider_id': 'fixture', 'mode': mode,
            'discovered_at': '2026-10-08T00:00:00Z', 'records': records,
            'relationships': [{'source_external_id': s, 'target_external_id': t, 'relation_type': k,
                               'confirmation_status': c, 'evidence': ['fixture relationship']} for s, t, k, c in relationships],
            'points': [{'external_id': 'temperature-a', 'equipment_external_id': 'ahu-a',
                        'controller_external_id': 'ctrl-a', 'name': '送风温度', 'user_address': 'USER/001',
                        'object_type': 'analog_input', 'quantity': 'temperature', 'unit': 'degC',
                        'mapping': {'simulation_key': 'temperature'}}],
            'samples': [], 'raw_evidence': {'file': 'fixture.json', 'site_id': 'test-site'}}


class TopologyTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / '.test-temp' / ('topology-' + uuid4().hex)
        self.directory.mkdir(parents=True)
        self.store = Store(self.directory / 'ecm.sqlite3')
        self.topology = Topology(self.store)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.directory)

    def adopt(self, payload=None, **options):
        discovery = self.topology.save_discovery(payload or fixture())
        return self.topology.adopt_batch(discovery['batch_id'], options)

    def test_preview_has_raw_evidence_but_no_equipment_or_points(self):
        batch = self.topology.save_discovery(fixture())
        self.assertEqual(self.store.devices(), [])
        self.assertEqual(self.store.points(), [])
        self.assertEqual(self.topology.nodes(), [])
        stored = self.topology.discovery_batches()[0]
        self.assertEqual(stored['result']['records'], batch['records'])
        self.assertEqual(stored['raw_evidence'], {'file': 'fixture.json', 'site_id': 'test-site'})
        records = self.topology.discovery_records(batch['batch_id'])
        self.assertEqual(len(records), 8)
        self.assertTrue(all(r['candidate_status'] == 'pending' and not r['confirmed'] for r in records))
        self.assertEqual(records[0]['source_key'], 'fixture:simulation')

    def test_adoption_creates_typed_assets_disabled_sources_and_point_identity(self):
        result = self.adopt()
        self.assertEqual((result['nodes_added'], result['devices_added'], result['points_added']), (8, 2, 1))
        self.assertEqual(result['pending_records'], 1)
        self.assertTrue(all(node['confirmed'] for node in self.topology.nodes() if node['identification_status'] == 'identified'))
        self.assertEqual(len(result['source_ids']), 2)
        for source in self.store.sources():
            self.assertEqual(source['driver_id'], 'simulation_site')
            self.assertEqual(source['config']['site_id'], 'test-site')
            self.assertFalse(source['enabled'])
            self.assertFalse(source['authorized'])
        point = self.store.points()[0]
        self.assertEqual(point['mapping']['simulation_key'], 'temperature')
        self.assertEqual(point['mapping']['user_address'], 'USER/001')
        self.assertEqual(point['mapping']['controller_external_id'], 'ctrl-a')
        point_node = self.topology.nodes('point')[0]
        self.assertEqual(point_node['point_id'], point['id'])
        self.assertEqual(point_node['object_type'], 'analog_input')
        self.assertEqual(point_node['user_address'], 'USER/001')
        self.assertEqual(point_node['metadata']['controller_external_id'], 'ctrl-a')
        self.assertEqual(self.store.integrity()['foreign_key_errors'], [])

    def test_many_to_many_is_kept_separately_from_device_archive(self):
        self.adopt()
        controls = [r for r in self.topology.relationships() if r['relation_type'] == 'controls']
        self.assertEqual(len(controls), 5)
        a = next(n for n in self.topology.nodes() if n['external_id'] == 'ctrl-a')
        self.assertEqual(len([r for r in controls if r['source_id'] == a['id']]), 2)
        equipment = next(n for n in self.topology.nodes() if n['external_id'] == 'ahu-a')
        self.assertEqual(len([r for r in controls if r['target_id'] == equipment['id']]), 2)
        self.assertEqual(len(self.store.devices()), 2)

    def test_unknown_identity_and_unknown_connection_survive_confirmation(self):
        result = self.adopt(confirm_relationships=True)
        unknown = next(n for n in self.topology.nodes() if n['external_id'] == 'pending')
        self.assertFalse(unknown['confirmed'])
        self.assertIsNone(unknown['device_id'])
        records = self.topology.discovery_records(result['batch_id'])
        self.assertTrue(all(r['confirmed'] for r in records if r['candidate_status'] == 'adopted'))
        self.assertEqual(next(r for r in records if r['external_id'] == 'pending')['candidate_status'], 'pending')
        unknown_relations = [r for r in self.topology.relationships() if r['confirmation_status'] == 'unknown']
        self.assertEqual(len(unknown_relations), 2)
        unconfirmed = [r for r in self.topology.relationships() if r['confirmation_status'] == 'unconfirmed']
        self.assertEqual(unconfirmed, [])
        with self.assertRaises(ValueError):
            self.topology.save_node(dict(unknown, confirmed=True))
        with self.assertRaises(ValueError):
            self.topology.save_relationship(dict(unknown_relations[-1], confirmation_status='confirmed'))

    def test_repeated_discovery_keeps_identity_even_after_display_name_changes(self):
        first = self.adopt()
        payload = fixture()
        payload['records'][4]['name'] = '已改名机组'
        second = self.adopt(payload)
        self.assertEqual(second['nodes_added'], 0)
        self.assertEqual(second['nodes_existing'], 8)
        self.assertEqual(second['devices_added'], 0)
        self.assertEqual(second['points_added'], 0)
        self.assertEqual(set(first['node_ids']), set(second['node_ids']))
        self.assertEqual(len(self.store.devices()), 2)
        self.assertEqual(len(self.store.points()), 1)
        self.assertEqual(len(self.topology.nodes()), 8)
        self.assertEqual(len(self.topology.relationships()), 9)

    def test_readopt_same_batch_is_idempotent(self):
        first = self.adopt()
        audits = self.store.db.execute('SELECT COUNT(*) FROM audit_log').fetchone()[0]
        second = self.topology.adopt_batch(first['batch_id'])
        self.assertTrue(second['already_adopted'])
        self.assertEqual(second['nodes_added'], 0)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM audit_log').fetchone()[0], audits)

    def test_distinct_namespaces_do_not_merge_same_vendor_external_ids(self):
        self.adopt()
        payload = fixture()
        payload['source_key'] = 'a-different-site'
        self.adopt(payload)
        self.assertEqual(len(self.store.devices()), 4)
        self.assertEqual(len(self.topology.nodes()), 16)

    def test_existing_source_identity_cannot_silently_switch_simulation_to_offline(self):
        self.adopt()
        payload = fixture('offline')
        payload['source_key'] = 'fixture:simulation'
        with self.assertRaises(ValueError):
            self.topology.save_discovery(payload)
        self.assertEqual(len(self.topology.discovery_batches()), 1)

    def test_unknown_controller_point_assignment_retains_origin_without_confirmation(self):
        payload = fixture()
        payload['points'][0]['controller_external_id'] = 'pending'
        self.adopt(payload)
        point = self.topology.nodes('point')[0]
        pending = next(node for node in self.topology.nodes() if node['external_id'] == 'pending')
        edge = next(relation for relation in self.topology.relationships() if relation['source_id'] == pending['id'] and relation['target_id'] == point['id'])
        self.assertEqual(edge['confirmation_status'], 'unknown')
        self.assertEqual(point['metadata']['controller_external_id'], 'pending')

    def test_identity_kind_conflict_is_rejected_before_new_batch_persisted(self):
        self.adopt()
        payload = fixture()
        payload['records'][4]['kind'] = 'controller'
        with self.assertRaises(ValueError):
            self.topology.save_discovery(payload)
        self.assertEqual(len(self.topology.discovery_batches()), 1)

    def test_relationship_evidence_type_and_missing_references_are_enforced(self):
        self.adopt()
        nodes = {n['external_id']: n for n in self.topology.nodes()}
        base = {'source_id': nodes['ctrl-a']['id'], 'target_id': nodes['ahu-a']['id'], 'relation_type': 'controls'}
        with self.assertRaises(ValueError):
            self.topology.save_relationship(dict(base, evidence=[]))
        with self.assertRaises(ValueError):
            self.topology.save_relationship(dict(base, source_id=nodes['gw']['id'], evidence=['manual']))
        with self.assertRaises(KeyError):
            self.topology.save_relationship(dict(base, source_id='missing', evidence=['manual']))

    def test_cross_type_hierarchy_cycles_are_rejected(self):
        self.adopt()
        nodes = {n['external_id']: n for n in self.topology.nodes()}
        with self.assertRaises(ValueError):
            self.topology.save_relationship({'source_id': nodes['ctrl-a']['id'], 'target_id': nodes['gw']['id'],
                'relation_type': 'contains', 'evidence': ['invalid circular cable diagram']})
        self.assertEqual(len(self.topology.relationships()), 9)

    def test_failed_adoption_rolls_back_devices_points_nodes_and_audit(self):
        payload = fixture()
        payload['relationships'].append({'source_external_id': 'ctrl-a', 'target_external_id': 'gw',
            'relation_type': 'contains', 'confirmation_status': 'unconfirmed', 'evidence': ['cycle']})
        batch = self.topology.save_discovery(payload)
        audits = self.store.db.execute('SELECT COUNT(*) FROM audit_log').fetchone()[0]
        with self.assertRaises(ValueError):
            self.topology.adopt_batch(batch['batch_id'])
        self.assertEqual(self.store.devices(), [])
        self.assertEqual(self.store.points(), [])
        self.assertEqual(self.store.sources(), [])
        self.assertEqual(self.topology.nodes(), [])
        self.assertEqual(self.topology.relationships(), [])
        self.assertIsNone(self.topology.discovery_batches()[0]['adopted_at'])
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM audit_log').fetchone()[0], audits)

    def test_preview_rejects_missing_foreign_identity_and_duplicate_identity(self):
        payload = fixture()
        payload['relationships'][0]['source_external_id'] = 'absent'
        with self.assertRaises(ValueError):
            self.topology.save_discovery(payload)
        payload = fixture()
        payload['records'].append(deepcopy(payload['records'][0]))
        with self.assertRaises(ValueError):
            self.topology.save_discovery(payload)
        self.assertEqual(self.topology.discovery_batches(), [])

    def test_offline_samples_repeat_with_original_record_identity(self):
        payload = fixture('offline')
        payload['samples'] = [{'point_external_id': 'temperature-a', 'timestamp': '2026-10-08T00:01:00Z',
            'value': 21.5, 'unit': 'degC', 'quality': 'good', 'record_id': 'raw-line-1'}]
        first = self.adopt(payload)
        second = self.adopt(payload)
        self.assertEqual((first['readings_added'], second['readings_added'], second['readings_skipped']), (1, 0, 1))
        self.assertEqual(len(self.store.points()), 1)
        self.assertEqual(self.store.latest(first['point_ids'][0])['value'], 21.5)
        self.assertEqual(self.store.sources()[0]['driver_id'], 'csv')
        self.assertTrue(self.store.sources()[0]['config']['offline'])

    def test_conflicting_offline_sample_rolls_back_whole_later_adoption(self):
        payload = fixture('offline')
        payload['samples'] = [{'point_external_id': 'temperature-a', 'timestamp': '2026-10-08T00:01:00Z',
            'value': 21.5, 'unit': 'degC', 'quality': 'good', 'record_id': 'raw-line-1'}]
        self.adopt(payload)
        before_nodes = self.topology.nodes()
        payload['records'][0]['name'] = 'Must not persist'
        payload['samples'][0]['value'] = 99
        batch = self.topology.save_discovery(payload)
        with self.assertRaises(ValueError):
            self.topology.adopt_batch(batch['batch_id'])
        self.assertEqual(self.topology.nodes(), before_nodes)
        self.assertEqual(self.store.summary()['readings'], 1)
        self.assertIsNone(self.topology.discovery_batches()[0]['adopted_at'])

    def test_repeated_mapping_change_requires_explicit_version(self):
        self.adopt()
        payload = fixture()
        payload['points'][0]['mapping']['simulation_key'] = 'humidity'
        batch = self.topology.save_discovery(payload)
        with self.assertRaises(ValueError):
            self.topology.adopt_batch(batch['batch_id'])
        self.assertEqual(self.store.points()[0]['mapping']['simulation_key'], 'temperature')

    def test_legacy_projection_picks_up_later_v1_assets_without_duplicate_adopted_nodes(self):
        self.adopt()
        self.store.save_device({'id': 'v1-device', 'name': 'CSV 后加入设备'})
        self.store.save_point({'id': 'v1-point', 'device_id': 'v1-device', 'name': '历史温度', 'quantity': 'temperature', 'unit': 'degC'})
        tree = self.topology.topology()
        self.assertEqual(len(tree['nodes']), 10)
        self.assertEqual(len([n for n in tree['nodes'] if n['source_key'] == 'legacy:v01']), 2)
        self.assertEqual(self.topology.project_legacy(), {'nodes_added': 0, 'relationships_added': 0})
        self.assertEqual(tree['summary']['equipment'], 3)
        self.assertEqual(tree['summary']['unknown'], 1)
        self.assertTrue(tree['roots'])

    def test_existing_confirmed_relation_is_preserved_on_repeated_unconfirmed_discovery(self):
        self.adopt(confirm_relationships=True)
        self.adopt()
        known = [r for r in self.topology.relationships() if r['relation_type'] != 'has_point' and r['confirmation_status'] != 'unknown']
        self.assertTrue(all(r['confirmation_status'] == 'confirmed' for r in known))

    def test_identity_is_immutable_and_archive_is_not_replaced(self):
        self.adopt()
        node = self.topology.nodes('equipment')[0]
        with self.assertRaises(ValueError):
            self.topology.save_node(dict(node, external_id='renamed-identity'))
        other_device = self.store.save_device({'id': 'other', 'name': '其他设备'})
        with self.assertRaises(ValueError):
            self.topology.save_node(dict(node, device_id=other_device['id']))

    def test_identity_only_partial_node_update_preserves_linked_archives_and_evidence(self):
        self.adopt()
        prior = self.topology.nodes('equipment')[0]
        edited = self.topology.save_node({'source_key': prior['source_key'], 'external_id': prior['external_id'], 'name': '人工核对名称'})
        self.assertEqual(edited['id'], prior['id'])
        self.assertEqual(edited['device_id'], prior['device_id'])
        self.assertEqual(edited['evidence'], prior['evidence'])
        self.assertEqual(edited['mode'], 'simulation')
        with self.assertRaises(ValueError):
            self.topology.save_node(dict(edited, mode='known_protocol'))


if __name__ == '__main__':
    unittest.main()
