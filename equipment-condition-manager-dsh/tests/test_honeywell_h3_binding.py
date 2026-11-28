import asyncio
import unittest
from datetime import datetime, timezone

from ecm.honeywell.offline_binding import read_fixture


class OfflineBindingTests(unittest.TestCase):
    def fixtures(self):
        now = datetime.now(timezone.utc).isoformat()
        points, rows = [], {}
        for i in range(5):
            item = f'fixture-{i}'
            typ = 'boolean' if i == 4 else 'float32'
            points.append({'id': f'p{i}', 'device_id': 'engineering-device', 'mapping_version': 1,
                           'mapping': {'mapping_id': f'm{i}', 'item_id': item,
                                       'type_conversion': {'ecm_representation': typ}}})
            rows[item] = {'raw_value': False if i == 4 else 0.0, 'raw_type': 'Boolean' if i == 4 else 'Float32',
                          'source_status_code': 0xc0, 'source_timestamp': now}
        return points, rows

    def test_identity_zero_and_false(self):
        points, rows = self.fixtures()
        result = asyncio.run(read_fixture(points, rows))
        self.assertEqual([r['mapping_id'] for r in result], [f'm{i}' for i in range(5)])
        self.assertEqual([r['value'] for r in result], [0.0, 0.0, 0.0, 0.0, 0])
        self.assertTrue(all(r['sample_origin'] == 'SIMULATED' for r in result))
        self.assertTrue(all(r['protocol'] == 'opc_da_mock' for r in result))

    def test_bad_and_uncertain_quality(self):
        points, rows = self.fixtures()
        rows['fixture-0']['source_status_code'] = 0
        rows['fixture-1']['source_status_code'] = 0x40
        result = asyncio.run(read_fixture(points, rows))
        self.assertIsNone(result[0]['value'])
        self.assertEqual(result[0]['quality'], 'bad')
        self.assertEqual(result[1]['quality'], 'uncertain')

    def test_rejects_duplicate_and_non_fixture(self):
        points, rows = self.fixtures()
        points[1]['mapping']['mapping_id'] = points[0]['mapping']['mapping_id']
        with self.assertRaises(ValueError): asyncio.run(read_fixture(points, rows))
        points, rows = self.fixtures()
        points[0]['mapping']['item_id'] = 'production'
        with self.assertRaises(ValueError): asyncio.run(read_fixture(points, rows))
