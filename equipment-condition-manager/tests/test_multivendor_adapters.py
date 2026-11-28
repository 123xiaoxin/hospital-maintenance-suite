"""Exercise the common SPI against actual parsers and isolated adapters."""
from pathlib import Path
import tempfile
import unittest

from ecm.adapters import AdapterRegistry
from ecm.drivers.base import ConfigurationError
from ecm.storage import Store

ROOT = Path(__file__).resolve().parents[1]


class CommonAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_vendor_imports_use_common_contract_and_preserve_native_addresses(self):
        for adapter, file in (('kepware_csv', 'kepware-simulated.csv'), ('wincc_csv', 'wincc-simulated.csv')):
            with self.subTest(adapter=adapter):
                instance = AdapterRegistry().create(adapter, {
                    'source_key': 'spi:' + adapter, 'simulated': True,
                    'content': (ROOT / 'examples/multivendor' / file).read_text(encoding='utf-8')})
                result = instance.import_file()
                self.assertEqual(len(result['points']), 6)
                self.assertTrue(all(p['mapping']['semantic_status'] == 'UNVERIFIED' for p in result['points']))
                expected_address = 'VD100' if adapter == 'kepware_csv' else 'SimChannel1.SimPLC1.LabUnitA.LabFloat100'
                self.assertTrue(any(expected_address in p['mapping']['native_address'] for p in result['points']))
                with self.assertRaises(ConfigurationError):
                    await instance.connect()

    async def test_common_discovery_produces_two_actual_simulated_topologies(self):
        for scenario, count in (('honeywell', 35), ('siemens', 8)):
            instance = AdapterRegistry().create('simulation_site', {'scenario': scenario, 'site_id': 'spi-' + scenario})
            result = await instance.discover()
            self.assertEqual(result['mode'], 'simulation')
            self.assertEqual(len(result['points']), count)
            self.assertGreaterEqual(sum(r['kind'] == 'channel' for r in result['records']), 2)

    async def test_common_read_lifecycle_preserves_false_and_zero_in_independent_da_mock(self):
        instance = AdapterRegistry().create('opc_da', {'simulation': True, 'mock_items': {
            'Tag.False': {'raw_value': False, 'raw_type': 'Boolean'},
            'Tag.Zero': {'raw_value': 0.0, 'raw_type': 'Float32'}}})
        points = [{'id': tag, 'unit': '', 'mapping': {'item_id': tag}} for tag in ('Tag.False', 'Tag.Zero')]
        await instance.connect()
        rows = await instance.read_points(points)
        self.assertIs(rows[0]['raw_value'], False)
        self.assertEqual(rows[1]['value'], 0)
        self.assertTrue(all(r['quality'] == 'good' and r['sample_origin'] == 'SIMULATED' for r in rows))
        await instance.disconnect()
        with self.assertRaises(ConfigurationError):
            await instance.read_points(points)
        with self.assertRaises(ConfigurationError):
            await instance.discover()
        with self.assertRaises(ConfigurationError):
            await instance.subscribe(points)

    async def test_common_measurement_csv_retains_existing_store_preview_contract(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.test-temp') as folder, Store(Path(folder) / 'ecm.sqlite3') as store:
            store.save_device({'id': 'original-device', 'code': 'original-code', 'name': '原机组'})
            instance = AdapterRegistry().create('csv', {'csv':
                'device_id,timestamp,point,value,unit\noriginal-device,2026-10-09T00:00:00Z,温度,0,degC\n'}, store=store)
            result = instance.import_file()
            self.assertEqual(result['valid'], 1)
            self.assertTrue(result['can_commit'])
            self.assertEqual(result['rows'][0]['value'], 0)
            self.assertEqual(store.summary()['readings'], 0)


if __name__ == '__main__':
    unittest.main()
