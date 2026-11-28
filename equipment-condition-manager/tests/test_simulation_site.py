"""Persisted stop/start and trustworthy simulator mapping tests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ecm.drivers.base import ConfigurationError, DriverError
from ecm.drivers.registry import Registry
from ecm.drivers.simulation_site import SimulatedSiteDriver
from ecm.honeywell.simulation import SiteRuntime, discover_site


class SiteRuntimeTests(unittest.TestCase):
    def test_state_is_default_stopped_persistent_and_independent_per_site(self):
        temporary_root = Path(__file__).resolve().parents[1] / '.test-temp'
        temporary_root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=temporary_root) as directory:
            database = str(Path(directory) / 'ecm.db')
            runtime = SiteRuntime(database)
            self.assertFalse(runtime.status()['running'])
            running = runtime.start()
            self.assertTrue(running['running'])
            self.assertTrue(SiteRuntime(database).status()['running'])
            self.assertFalse(runtime.status('other-site')['running'])
            self.assertEqual(runtime.start()['started_at'], running['started_at'])
            self.assertFalse(runtime.stop()['running'])
            self.assertFalse(SiteRuntime(database).status()['running'])


class SiteDriverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary_root = Path(__file__).resolve().parents[1] / '.test-temp'
        temporary_root.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=temporary_root)
        self.db_path = str(Path(self.directory.name) / 'ecm.db')
        self.runtime = SiteRuntime(self.db_path)
        self.config = {'simulation': True, 'site_id': 'honeywell-demo', 'equipment_id': 'or-01', 'db_path': self.db_path}
        self.points = [{**point, 'id': point['external_id'], 'mapping_version': 2}
                       for point in discover_site({})['points'] if point['equipment_external_id'] == 'or-01']

    async def asyncTearDown(self):
        self.directory.cleanup()

    async def test_registry_driver_reads_sane_changing_values_and_never_networks(self):
        self.runtime.start()
        driver = Registry().create('simulation_site', self.config)
        await driver.connect()
        with patch('socket.socket', side_effect=AssertionError('simulation must not network')):
            first = await driver.read_points(self.points)
            with patch('ecm.drivers.simulation_site.time.time', return_value=__import__('time').time() + 18):
                second = await driver.read_points(self.points)
        self.assertEqual(len(first), 7)
        self.assertTrue(all(row['quality'] == 'good' and row['simulated'] for row in first))
        self.assertTrue(all(row['mapping_version'] == 2 for row in first))
        values = {point['mapping']['simulation_key']: row['value'] for point, row in zip(self.points, first)}
        self.assertTrue(18 <= values['temperature'] <= 26)
        self.assertTrue(45 <= values['humidity'] <= 60)
        self.assertTrue(all(0 <= values[key] <= 100 for key in ('chilled_valve', 'airflow_valve')))
        self.assertTrue(all(values[key] in (0, 1) for key in ('fan', 'electric_heat', 'alarm')))
        self.assertNotEqual(first[0]['value'], second[0]['value'])
        self.assertFalse((await driver.health_check())['hardware_verified'])
        await driver.disconnect()

    async def test_pause_prevents_new_readings_then_resume_reconnects(self):
        driver = SimulatedSiteDriver(self.config)
        with self.assertRaises(DriverError):
            await driver.connect()
        self.runtime.start()
        await driver.connect()
        self.assertEqual((await driver.read_points(self.points))[0]['quality'], 'good')
        self.runtime.stop()
        with self.assertRaisesRegex(DriverError, '过期'):
            await driver.read_points(self.points)
        await driver.disconnect()
        self.runtime.start()
        await driver.connect()
        self.assertEqual((await driver.read_points(self.points))[0]['quality'], 'good')
        await driver.disconnect()

    async def test_mapping_wrong_unit_or_equipment_is_bad_not_fabricated(self):
        self.runtime.start()
        driver = SimulatedSiteDriver(self.config)
        await driver.connect()
        wrong = [{**self.points[0], 'unit': 'Pa'},
                 {**self.points[0], 'mapping': {'simulation_key': 'temperature', 'equipment_id': 'or-02'}}]
        rows = await driver.read_points(wrong)
        self.assertTrue(all(row['quality'] == 'bad' and row['value'] is None for row in rows))
        await driver.disconnect()

    async def test_real_hardware_mode_and_unknown_equipment_rejected(self):
        for config in ({**self.config, 'simulation': False}, {**self.config, 'equipment_id': 'other'},
                       {**self.config, 'db_path': ''}):
            with self.subTest(config=config), self.assertRaises(ConfigurationError):
                SimulatedSiteDriver(config)


if __name__ == '__main__':
    unittest.main()
