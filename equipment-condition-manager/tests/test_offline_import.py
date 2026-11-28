"""Intermediate schema and referential/quality checks, preserving source evidence."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from ecm.discovery.engine import Engine
from ecm.honeywell.import_adapter import SymmetrEImportAdapter


def document():
    return {'schema_version': 1, 'source_key': 'symmetre:authorized-copy', 'source_system': 'SymmetrE R410.2 export',
        'records': [{'external_id': 'ctrl1', 'kind': 'controller', 'name': 'DDC 1', 'model': 'XL50A-UPC'},
                    {'external_id': 'ahu1', 'kind': 'equipment', 'name': 'AHU 1'},
                    {'external_id': 'temp1', 'kind': 'point', 'name': 'temperature'},
                    {'external_id': 'unknown', 'kind': 'controller', 'name': 'unknown',
                     'identification_status': 'unknown', 'evidence': [{'raw': 'original record fragment'}]}],
        'relationships': [{'source_external_id': 'ctrl1', 'target_external_id': 'ahu1',
                            'relation_type': 'controls', 'confirmation_status': 'unknown'}],
        'points': [{'external_id': 'temp1', 'equipment_external_id': 'ahu1', 'controller_external_id': 'ctrl1',
                    'name': 'temperature', 'user_address': 'HOSP.OR01.TEMP', 'unit': 'degC', 'quantity': 'temperature'}],
        'samples': [{'point_external_id': 'temp1', 'timestamp': '2026-10-08T19:00:00+08:00',
                     'value': 21.8, 'unit': 'degC', 'record_id': 'row1', 'quality': 'good'}]}


class ImportAdapterTests(unittest.TestCase):
    def parse(self, data):
        return Engine().run('offline_import', {'format': 'json', 'content': json.dumps(data, ensure_ascii=False)})

    def test_json_offline_keeps_id_address_quality_timestamp_and_unknown_evidence(self):
        result = self.parse(document())
        self.assertEqual(result['mode'], 'offline')
        self.assertEqual(result['samples'][0]['timestamp'], '2026-10-08T11:00:00.000000Z')
        self.assertEqual(result['points'][0]['mapping']['user_address'], 'HOSP.OR01.TEMP')
        self.assertEqual(result['records'][3]['evidence'], [{'raw': 'original record fragment'}])
        self.assertEqual(result['relationships'][0]['confirmation_status'], 'unknown')
        self.assertFalse(result['raw_evidence']['proprietary_decoding'])
        self.assertFalse(result['raw_evidence']['live_sampling'])
        self.assertEqual(result['raw_evidence']['original']['source_system'], 'SymmetrE R410.2 export')

    def test_csv_points_reference_external_ids_without_name_matching(self):
        content = ('record_type,external_id,kind,name,equipment_id,controller_id,user_address,unit,point_key,timestamp,value,record_id\n'
                   'node,c1,controller,Duplicate,,,,,,,,\n'
                   'node,e1,equipment,Duplicate,,,,,,,,\n'
                   'point,p1,,temperature,e1,c1,USER.001,degC,,,,\n'
                   'sample,,,,,,,degC,p1,2026-10-08T12:00:00Z,22,rec1\n')
        result = Engine().run('offline_import', {'format': 'csv', 'content': content, 'source_key': 'csv:1'})
        self.assertEqual(result['points'][0]['equipment_external_id'], 'e1')
        self.assertEqual(result['points'][0]['controller_external_id'], 'c1')
        self.assertEqual(result['samples'][0]['quality'], 'uncertain')
        self.assertEqual(result['samples'][0]['value'], 22)

    def test_missing_equipment_point_controller_and_relationship_fail(self):
        cases = []
        a = document(); a['points'][0]['equipment_external_id'] = 'absent'; cases.append(a)
        a = document(); a['points'][0]['controller_external_id'] = 'ahu1'; cases.append(a)
        a = document(); a['records'] = [record for record in a['records'] if record['kind'] != 'point']; cases.append(a)
        a = document(); a['relationships'][0]['target_external_id'] = 'absent'; cases.append(a)
        for data in cases:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.parse(data)

    def test_duplicate_id_and_unproven_confirmation_fail(self):
        a = document(); a['records'].append(copy.deepcopy(a['records'][0]))
        with self.assertRaisesRegex(ValueError, '重复'):
            self.parse(a)
        a = document(); a['relationships'][0]['confirmation_status'] = 'confirmed'
        with self.assertRaisesRegex(ValueError, '证据'):
            self.parse(a)

    def test_bad_timezone_nonfinite_wrong_unit_and_empty_good_value_fail(self):
        for changes in ({'timestamp': '2026-10-08T12:00:00'}, {'value': float('nan')}, {'value': float('inf')},
                        {'unit': 'Pa'}, {'value': None}, {'value': True}):
            data = document(); data['samples'][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.parse(data)
        data = document(); data['samples'][0].update(value=None, quality='bad')
        self.assertIsNone(self.parse(data)['samples'][0]['value'])

    def test_record_identity_duplicates_fail_and_raw_value_is_preserved(self):
        data = document(); data['samples'].append(copy.deepcopy(data['samples'][0]))
        with self.assertRaises(ValueError):
            self.parse(data)
        data = document(); data['samples'][0]['raw_value'] = {'raw_register': 218}
        self.assertEqual(self.parse(data)['samples'][0]['raw_value'], {'raw_register': 218})

    def test_path_url_proprietary_formats_and_credential_payload_are_rejected(self):
        adapter = SymmetrEImportAdapter()
        self.assertTrue(all(not item['available'] for item in adapter.capabilities() if item['format'] not in ('csv', 'json')))
        for config in ({'format': 'odbc', 'content': '{}'}, {'format': 'json', 'path': 'C:/hospital/engineer.db'},
                       {'format': 'json', 'url': 'http://192.0.2.2/export'}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                adapter.parse(config)
        data = document(); data['records'][0]['metadata'] = {'password': 'sensitive'}
        with self.assertRaisesRegex(ValueError, '凭据'):
            self.parse(data)

    def test_schema_rejects_unknown_fields_and_mismatched_source_key(self):
        data = document(); data['unknown_field'] = True
        with self.assertRaises(ValueError):
            self.parse(data)
        with self.assertRaisesRegex(ValueError, 'source_key'):
            SymmetrEImportAdapter().parse({'format': 'json', 'source_key': 'other', 'content': json.dumps(document())})

    def test_repository_samples_load_through_actual_adapter(self):
        examples = Path(__file__).resolve().parents[1] / 'examples' / 'v02'
        result = Engine().run('offline_import', {'format': 'json', 'content': (examples / 'symmetre-intermediate.json').read_text(encoding='utf-8')})
        self.assertTrue(result['samples'])
        csv_result = Engine().run('offline_import', {'format': 'csv', 'source_key': 'example:csv',
            'content': (examples / 'symmetre-intermediate.csv').read_text(encoding='utf-8')})
        self.assertTrue(csv_result['points'])

    def test_repository_samples_adopt_into_history_with_unknown_evidence_preserved(self):
        from ecm.storage import Store
        from ecm.topology import Topology
        examples = Path(__file__).resolve().parents[1] / 'examples' / 'v02'
        for format_id, filename, source_key, expected in (
                ('json', 'symmetre-intermediate.json', None, 3),
                ('csv', 'symmetre-intermediate.csv', 'example:csv', 2)):
            config = {'format': format_id, 'content': (examples / filename).read_text(encoding='utf-8')}
            if source_key:
                config['source_key'] = source_key
            temporary_root = Path(__file__).resolve().parents[1] / '.test-temp'
            temporary_root.mkdir(exist_ok=True)
            with self.subTest(format=format_id), tempfile.TemporaryDirectory(dir=temporary_root) as directory:
                result = Engine().run('offline_import', config)
                with Store(Path(directory) / 'ecm.db') as store:
                    topology = Topology(store)
                    batch = topology.save_discovery(result)
                    self.assertEqual(store.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0], 0)
                    topology.adopt_batch(batch['batch_id'], {'confirm_relationships': True})
                    self.assertEqual(store.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0], expected)
                    if format_id == 'json':
                        unknown = next(node for node in topology.nodes() if node['external_id'] == 'unknown-fragment')
                        self.assertEqual(unknown['identification_status'], 'unknown')
                        self.assertFalse(unknown['confirmed'])
                    repeated = topology.save_discovery(result)
                    topology.adopt_batch(repeated['batch_id'], {'confirm_relationships': True})
                    self.assertEqual(store.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0], expected)


if __name__ == '__main__':
    unittest.main()
