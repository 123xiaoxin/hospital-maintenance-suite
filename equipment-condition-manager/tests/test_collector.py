import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ecm.collector import Collector
from ecm.storage import Store


class FakeDriver:
    active = 0
    peak = 0
    closed = 0
    failing = False
    delay = .02

    def __init__(self, config):
        self.config = config

    async def connect(self):
        if self.failing:
            raise TimeoutError('simulated disconnected device')

    async def read_points(self, points):
        FakeDriver.active += 1
        FakeDriver.peak = max(FakeDriver.active, FakeDriver.peak)
        try:
            await asyncio.sleep(self.delay)
            return [{'point_id': p['id'], 'value': 0, 'raw_value': 0, 'quality': 'good',
                     'observed_at': '2026-10-08T00:00:00Z'} for p in points]
        finally:
            FakeDriver.active -= 1

    async def disconnect(self):
        FakeDriver.closed += 1


class Registry:
    def create(self, driver, config):
        return FakeDriver(config)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'ecm.sqlite3'
        self.store = Store(self.path)
        FakeDriver.active = FakeDriver.peak = FakeDriver.closed = 0
        FakeDriver.failing = False
        FakeDriver.delay = .02
        for i in (1, 2):
            device = self.store.save_device({'id': f'd{i}', 'name': f'Device {i}'})
            source = self.store.save_source({'id': f's{i}', 'device_id': device['id'], 'driver_id': 'modbus_rtu',
                                             'config': {'port': 'COM-TEST', 'simulation': True},
                                             'enabled': True, 'authorized': True, 'interval_seconds': .05, 'timeout_seconds': .1})
            self.store.save_point({'id': f'p{i}', 'device_id': device['id'], 'source_id': source['id'], 'name': 'temperature', 'unit': 'C'})
        self.collector = Collector(self.path, Registry())

    def tearDown(self):
        self.collector.stop()
        self.store.close()
        self.temp.cleanup()

    def test_zero_value_and_repeated_poll_are_distinct(self):
        self.collector.run_once('s1')
        self.collector.run_once('s1')
        rows = self.store.readings('p1')['items']
        self.assertEqual(len(rows), 2)
        self.assertEqual([r['value'] for r in rows], [0, 0])
        self.assertEqual(FakeDriver.closed, 2)

    def test_authorization_and_multinstance_lease(self):
        self.collector.start()
        other = Collector(self.path, Registry())
        with self.assertRaises(ValueError):
            other.start()
        with self.assertRaises(ValueError):
            other.run_once('s1')
        self.collector.stop()
        self.store.save_source({'id': 's1', 'enabled': False, 'authorized': False})
        with self.assertRaises(ValueError):
            self.collector.run_once('s1')

    def test_serial_bus_serialization_shutdown_and_restart(self):
        FakeDriver.delay = .04
        self.collector.start()
        deadline = time.monotonic()+3
        while time.monotonic() < deadline and self.store.summary()['readings'] < 2:
            time.sleep(.02)
        self.collector.stop()
        self.assertGreaterEqual(self.store.summary()['readings'], 2)
        self.assertEqual(FakeDriver.peak, 1)
        self.assertFalse(self.collector.status()['running'])
        self.collector.start()
        self.collector.stop()

    def test_failure_backoff_and_recovery_without_fabrication(self):
        FakeDriver.failing = True
        self.collector.start()
        deadline = time.monotonic()+2
        while time.monotonic() < deadline:
            status = self.collector.status()
            if status['sources'].get('s1', {}).get('retry_in_seconds'):
                break
            time.sleep(.02)
        self.assertTrue(all(r['value'] is None and r['quality'] == 'bad' for r in self.store.readings('p1')['items']))
        self.assertGreater(status['sources']['s1']['retry_in_seconds'], .05)
        FakeDriver.failing = False
        deadline = time.monotonic()+2
        while time.monotonic() < deadline and not any(r['quality'] == 'good' for r in self.store.readings('p1')['items']):
            time.sleep(.02)
        self.collector.stop()
        self.assertTrue(any(r['quality'] == 'good' for r in self.store.readings('p1')['items']))
        self.assertTrue(any(r['status'] == 'failed' for r in self.collector.status()['runs']))

    def test_cancel_releases_resources_and_device_disable(self):
        FakeDriver.delay = 3
        self.collector.start()
        deadline = time.monotonic()+2
        while time.monotonic() < deadline and not FakeDriver.active:
            time.sleep(.01)
        self.collector.stop()
        self.assertEqual(FakeDriver.active, 0)
        self.assertGreater(FakeDriver.closed, 0)
        self.assertTrue(all(r['value'] is None and r['quality'] == 'bad' for r in self.store.readings('p1')['items']))
        self.store.save_device({'id': 'd1', 'enabled': False})
        with self.assertRaises(ValueError):
            self.collector.run_once('s1')

    def test_serial_aliases_and_manual_start_collision(self):
        self.assertEqual(self.collector._bus({'driver_id': 'modbus_rtu', 'config': {'com_port': ' com3 '}}),
                         self.collector._bus({'driver_id': 'modbus_rtu', 'config': {'port': 'COM3'}}))
        FakeDriver.delay = 1
        self.store.save_source({'id': 's1', 'timeout_seconds': 2})
        thread = threading.Thread(target=self.collector.run_once, args=('s1',))
        thread.start()
        deadline = time.monotonic()+2
        while time.monotonic() < deadline and not self.collector.status()['manual_running']:
            time.sleep(.01)
        with self.assertRaises(ValueError):
            self.collector.start()
        self.collector.stop()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.collector.status()['manual_running'])
        self.assertEqual(FakeDriver.active, 0)


if __name__ == '__main__':
    unittest.main()
