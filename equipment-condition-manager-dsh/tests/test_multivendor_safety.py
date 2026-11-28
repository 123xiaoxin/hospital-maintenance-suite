"""Safety gates exercised without any hospital endpoint or production transport."""
import ast
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from ecm.discovery.engine import Engine
from ecm.drivers.bacnet_ip import BACnetIPDriver
from ecm.drivers.base import ConfigurationError
from ecm.drivers.decoding import read_request
from ecm.drivers.modbus_rtu import ModbusRTUDriver
from ecm.drivers.modbus_tcp import ModbusTCPDriver
from ecm.drivers.opc_ua import OPCUADriver
from ecm.semantics import Semantics, reading_contract
from ecm.storage import Store

ROOT = Path(__file__).resolve().parents[1]


class SemanticSafetyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='ecm-safety-')
        self.store = Store(Path(self.folder.name) / 'fixture.sqlite3')
        self.store.save_device({'id': 'D', 'name': 'Isolated fixture'})
        self.store.save_source({'id': 'S', 'device_id': 'D', 'driver_id': 'csv', 'config': {'simulation': True}})
        self.point = self.store.save_point({'id': 'P', 'device_id': 'D', 'source_id': 'S',
            'name': 'LabFloat100', 'quantity': 'unknown', 'unit': '',
            'mapping': {'native_tag': 'LabFloat100', 'native_address': 'VD100', 'raw_type': 'Float',
                        'semantic_status': 'UNVERIFIED'}})

    def tearDown(self):
        self.store.close()
        self.folder.cleanup()

    def test_direct_point_creation_cannot_assert_reviewed_verified_or_invalid_semantics(self):
        for state in ('REVIEWED', 'VERIFIED', 'GOOD', None):
            with self.subTest(state=state), self.assertRaises(ValueError):
                self.store.save_point({**self.point, 'id': 'BYPASS', 'name': 'Bypass',
                    'mapping': {**self.point['mapping'], 'semantic_status': state,
                        'semantic_reviewer': 'Claim', 'semantic_evidence': ['Caller claim']}})
        self.assertEqual(len(self.store.points()), 1)

    def test_reviewed_mapping_cannot_be_reinterpreted_by_legacy_point_api(self):
        reviewed = Semantics(self.store).bind('P', {'expected_mapping_version': 1, 'status': 'VERIFIED',
            'semantic_key': 'fixture.temperature', 'quantity': 'temperature', 'unit': 'degC',
            'reviewer': 'Fixture reviewer', 'evidence': ['Simulation fixture contract only']})
        changes = [{'mapping': {**reviewed['mapping'], 'semantic_status': 'UNVERIFIED'}},
                   {'mapping': {**reviewed['mapping'], 'native_address': 'VD8000'}, 'mapping_version': 3},
                   {'quantity': 'pressure'}, {'unit': 'Pa'}]
        for fields in changes:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.store.save_point({**reviewed, **fields})
        current = self.store.point('P')
        self.assertEqual(current['mapping_version'], 2)
        self.assertEqual(current['mapping']['native_address'], 'VD100')
        self.assertEqual(len(Semantics(self.store).history('P')), 2)

    def test_reading_cannot_claim_live_or_verified_and_false_zero_remain_data(self):
        self.store.insert_readings([{'point_id': 'P', 'device_id': 'D', 'source_id': 'S',
            'value': 0, 'raw_value': False, 'quality': 'good', 'unit': '', 'observed_at': '2026-10-09T01:00:00Z',
            'idempotency_key': 'false-zero', 'mapping_version': 1, 'source_timestamp': None,
            'sample_origin': 'LIVE_VERIFIED', 'semantic_status': 'VERIFIED'}])
        row = reading_contract(self.store, self.store.latest('P'))
        self.assertEqual(row['sample_origin'], 'SIMULATED')
        self.assertEqual(row['semantic_status'], 'UNVERIFIED')
        self.assertIsNone(row['source_timestamp'])
        self.assertEqual(row['value'], 0)
        self.assertIs(row['raw_value'], False)
        self.assertEqual(row['unit'], '')


class DiscoverySafetyTests(unittest.TestCase):
    def test_scan_broadcast_probe_and_real_cbus_are_rejected_before_provider_execution(self):
        provider = Mock()
        engine = Engine()
        engine.register('spy', provider)
        for flag in ('scan', 'scan_network', 'broadcast', 'probe', 'active_discovery'):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                engine.run('spy', {flag: True})
        with self.assertRaises(ValueError):
            engine.run('honeywell_c_bus', {'authorized': True})
        provider.assert_not_called()
        self.assertTrue(all(not entry['production_discovery_enabled'] and not entry['active_discovery']
                            for entry in engine.providers()))

    def test_ua_endpoint_aliases_credentials_or_ipv6_cannot_trigger_dns_resolution(self):
        base = {'simulation': True, 'security_policy': 'NoSecurity', 'security_mode': 'None',
                'allow_insecure_lab': True}
        urls = ['opc.tcp://127.1:4840/', 'opc.tcp://0177.0.0.1:4840/', 'opc.tcp://127.0.0.1.:4840/',
                'opc.tcp://[::1]:4840/', 'opc.tcp://localhost:4840/',
                'opc.tcp://127.0.0.1:4840/?redirect=example.invalid',
                'opc.tcp://username@127.0.0.1:4840/']
        with patch('socket.getaddrinfo') as resolver:
            for url in urls:
                with self.subTest(url=url), self.assertRaises(ConfigurationError):
                    OPCUADriver({**base, 'endpoint': url})
            resolver.assert_not_called()

    def test_runtime_read_drivers_have_no_industrial_write_or_control_calls(self):
        forbidden = {'write_value', 'write_values', 'write_attribute', 'write_attributes', 'write_property',
                     'WriteProperty', 'write_points', 'set_values', 'call_method', 'reinitialize_device',
                     'device_communication_control', 'who_is', 'WhoIsRequest', 'CreateObject', 'Dispatch'}
        findings = []
        for directory in (ROOT / 'ecm/drivers', ROOT / 'ecm/discovery'):
            for file in directory.glob('*.py'):
                tree = ast.parse(file.read_text(encoding='utf-8'), filename=str(file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call):
                        name = node.func.attr if isinstance(node.func, ast.Attribute) else (
                            node.func.id if isinstance(node.func, ast.Name) else '')
                        if name in forbidden:
                            findings.append((str(file.relative_to(ROOT)), node.lineno, name))
        self.assertEqual(findings, [])
        for function in range(1, 128):
            if function in (1, 2, 3, 4):
                self.assertEqual(read_request(function, 0, 1)[0], function)
            else:
                with self.subTest(function=function), self.assertRaises(ConfigurationError):
                    read_request(function, 0, 1)


class LegacyDriverAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_unauthorized_real_transports_never_open_socket_serial_or_bacnet_application(self):
        serial_factory, bacnet_factory = Mock(), Mock()
        drivers = [ModbusTCPDriver({'simulation': False, 'host': '192.0.2.123'}),
                   ModbusRTUDriver({'simulation': False, 'port': 'COM199'}, serial_factory=serial_factory),
                   BACnetIPDriver({'simulation': False, 'host': '192.0.2.123', 'local_address': '127.0.0.1:0'},
                                  transport_factory=bacnet_factory)]
        with patch('asyncio.open_connection', new_callable=AsyncMock) as socket:
            for driver in drivers:
                with self.subTest(driver=driver.driver_id), self.assertRaises(ConfigurationError):
                    await driver.connect()
                self.assertFalse(driver.connected)
            socket.assert_not_called()
        serial_factory.assert_not_called()
        bacnet_factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
