"""Real drivers feed the same stored history used by CSV and the API."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from ecm.collector import Collector
from ecm.drivers.simulation import ModbusSimulator
from ecm.imports import Imports
from ecm.storage import Store


class SimulationPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_rtu_bacnet_csv_share_query_contract_and_failed_tcp_is_null(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'ecm.sqlite3'
            with Store(path) as store:
                store.save_device({'id': 'D1', 'code': 'AHU-1', 'name': 'Isolated laboratory'})
                simulator = await ModbusSimulator().start()
                collector = Collector(path)
                try:
                    definitions = [
                        ('tcp', 'modbus_tcp', {'host': '127.0.0.1', 'port': simulator.port, 'unit_id': 1, 'simulation': True},
                         {'function_code': 3, 'address': 0, 'data_type': 'uint16', 'scale': .1}, 'degC'),
                        ('rtu', 'modbus_rtu', {'port': 'COM-SIMULATED', 'simulation': True},
                         {'function_code': 3, 'address': 0, 'data_type': 'uint16', 'scale': .1}, 'degC'),
                        ('bac', 'bacnet_ip', {'host': '127.0.0.1', 'simulation': True},
                         {'object_type': 'analog-input', 'object_instance': 1, 'property': 'presentValue'}, 'degC'),
                    ]
                    for sid, driver, config, mapping, unit in definitions:
                        store.save_source({'id': sid, 'device_id': 'D1', 'driver_id': driver, 'config': config,
                                           'enabled': True, 'authorized': True, 'timeout_seconds': .4})
                        store.save_point({'id': 'P-'+sid, 'device_id': 'D1', 'source_id': sid, 'name': sid, 'unit': unit, 'mapping': mapping})
                        await asyncio.to_thread(collector.run_once, sid)
                        latest = store.latest('P-'+sid)
                        self.assertEqual(latest['quality'], 'good', latest)
                        self.assertAlmostEqual(latest['value'], 18.6)
                        self.assertEqual(latest['source_type'], driver)
                    preview = Imports(store).preview({'csv': 'device_id,timestamp,point,value,unit\nAHU-1,2026-10-08T00:00:00Z,offline,18.6,degC'})
                    self.assertTrue(preview['can_commit'])
                    Imports(store).commit({'preview_id': preview['preview_id']})
                    self.assertEqual(store.summary()['readings'], 4)
                    for point in store.points('D1'):
                        history = store.readings(point['id'])
                        self.assertEqual(history['total'], 1)
                        self.assertEqual(history['items'][0]['unit'], 'degC')
                    await simulator.close()
                    await asyncio.to_thread(collector.run_once, 'tcp')
                    latest = store.latest('P-tcp')
                    self.assertIsNone(latest['value'])
                    self.assertEqual(latest['quality'], 'bad')
                    self.assertEqual(store.readings('P-tcp')['total'], 2)
                    self.assertEqual(collector.status()['runs'][0]['status'], 'failed')
                    self.assertTrue(store.integrity()['ok'])
                finally:
                    collector.stop()
                    await simulator.close()


if __name__ == '__main__':
    unittest.main()
