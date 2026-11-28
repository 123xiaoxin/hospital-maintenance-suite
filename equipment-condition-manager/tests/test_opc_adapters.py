"""Real encrypted loopback UA tests and separate DA mock contract tests."""
import asyncio
import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from ecm.adapters import AdapterRegistry
from ecm.drivers.base import ConfigurationError, DriverError
from ecm.drivers.opc_ua import OPCUADriver, ua_sample
from ecm.drivers.opc_da import OPCDABridgeDriver
from scripts.opc_lab_server import OPCLabServer, SERVER_URI, make_certificate


def point(identity, node):
    return {'id': identity, 'unit': '', 'mapping_version': 3,
            'mapping': {'node_id': node, 'semantic_status': 'UNVERIFIED'}}


class AdapterCatalogTests(unittest.TestCase):
    def test_catalog_is_read_only_and_explicit_about_unavailable_capabilities(self):
        registry = AdapterRegistry()
        entries = registry.list()
        self.assertEqual(len(entries), 10)
        self.assertTrue(all(e['read_only'] and not e['production_enabled'] for e in entries))
        self.assertTrue(all(not e['supports_subscribe'] for e in entries))
        self.assertTrue(all(e['real_connection_status'] == 'BLOCKED' for e in entries))
        self.assertTrue(registry.get('wincc_csv')['supports_import'])
        self.assertTrue(registry.get('opc_ua')['supports_discovery'])
        self.assertFalse(registry.get('opc_da')['supports_discovery'])
        self.assertEqual(registry.get('opc_da')['verification_scope'], 'mock_only')
        entries[0]['read_only'] = False
        self.assertTrue(registry.list()[0]['read_only'])

    def test_capabilities_do_not_allow_writable_or_production_registration(self):
        registry = AdapterRegistry()
        for flags in ({'read_only': False}, {'production_enabled': True}, {'supports_read': 'yes'}):
            with self.assertRaises(ConfigurationError):
                registry.register('test', 'unsafe', **flags)
        with self.assertRaises(ConfigurationError):
            registry.get('not-installed')


class UASafetyTests(unittest.TestCase):
    def test_remote_dns_credentials_production_and_security_downgrade_rejected(self):
        base = {'simulation': True, 'endpoint': 'opc.tcp://127.0.0.1:12345/lab/',
                'security_policy': 'NoSecurity', 'security_mode': 'None', 'allow_insecure_lab': True}
        invalid = [{'endpoint': 'opc.tcp://192.0.2.2:4840/'},
                   {'endpoint': 'opc.tcp://localhost:4840/'},
                   {'endpoint': 'opc.tcp://user:password@127.0.0.1:4840/'},
                   {'simulation': False, 'authorized': True}, {'allow_insecure_lab': False},
                   {'security_policy': 'Basic256', 'security_mode': 'Sign'},
                   {'confirmed_node_ids': ['ns=2;s=tag;srv=1']}]
        with patch('asyncio.open_connection') as socket:
            for fields in invalid:
                with self.subTest(fields=fields), self.assertRaises(ConfigurationError):
                    OPCUADriver({**base, **fields})
            socket.assert_not_called()

    def test_default_requires_encryption_and_explicit_trust(self):
        with self.assertRaises(ConfigurationError):
            OPCUADriver({'simulation': True, 'endpoint': 'opc.tcp://127.0.0.1:12345/'})
        self.assertFalse(hasattr(OPCUADriver, 'write_points'))
        self.assertFalse(hasattr(OPCUADriver, 'write'))
        self.assertFalse(hasattr(OPCUADriver, 'call'))


class UASampleContractTests(unittest.TestCase):
    def test_unsupported_binary_datetime_array_are_bad_and_json_safe(self):
        from asyncua import ua
        for raw, data_type in [(b'\x01\x02', ua.VariantType.ByteString),
                (datetime(2026, 10, 9, tzinfo=timezone.utc), ua.VariantType.DateTime),
                ([1.0, 2.0], ua.VariantType.Double)]:
            with self.subTest(data_type=data_type):
                value = ua.DataValue(ua.Variant(raw, data_type))
                row = ua_sample(point('unknown', 'ns=2;s=Unknown'), value)
                self.assertEqual(row['quality'], 'bad')
                self.assertIsNone(row['value'])
                json.dumps(row, allow_nan=False)

    def test_nonfinite_values_and_explicit_bad_raw_scalar_are_preserved_without_fabricated_values(self):
        from asyncua import ua
        pt = point('invalid', 'ns=2;s=Invalid')
        value = ua.DataValue(ua.Variant(float('nan'), ua.VariantType.Double))
        row = ua_sample(pt, value)
        self.assertEqual(row['quality'], 'bad')
        self.assertIsNone(row['value'])
        self.assertEqual(row['raw_value'], {'non_finite': 'nan'})
        json.dumps(row, allow_nan=False)
        bad = ua.DataValue(ua.Variant(99, ua.VariantType.Int16), StatusCode=ua.StatusCode(ua.StatusCodes.BadSensorFailure))
        row = ua_sample(pt, bad)
        self.assertIsNone(row['value'])
        self.assertEqual(row['raw_value'], 99)


class UACommunicationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='ecm-opc-lab-')
        self.lab = await OPCLabServer(self.folder.name).start()
        self.driver = OPCUADriver(self.lab.config)

    async def asyncTearDown(self):
        await self.driver.disconnect()
        await self.lab.stop()
        self.folder.cleanup()

    async def test_real_encrypted_read_preserves_false_zero_type_quality_and_timestamps(self):
        await self.driver.connect()
        self.assertEqual(self.driver._client.security_policy.Mode.name, 'SignAndEncrypt')
        nodes = {name: node.nodeid.to_string() for name, node in self.lab.nodes.items()}
        rows = await self.driver.read_points([point(name, node) for name, node in nodes.items()])
        values = {row['point_id']: row for row in rows}
        self.assertEqual(values['Zero']['value'], 0)
        self.assertIs(values['False']['raw_value'], False)
        self.assertEqual(values['False']['value'], 0)
        self.assertEqual(values['Bad']['quality'], 'bad')
        self.assertIsNone(values['Bad']['value'])
        # The UA server intentionally strips Value on Bad status; never invent
        # a substitute from its internal fixture or a previous good sample.
        self.assertIsNone(values['Bad']['raw_value'])
        self.assertEqual(values['Uncertain']['quality'], 'uncertain')
        self.assertEqual(values['Text']['quality'], 'bad')
        self.assertIsNone(values['Text']['value'])
        self.assertTrue(all(row['source_timestamp'].endswith('Z') for row in rows))
        self.assertTrue(all(row['mapping_version'] == 3 and row['unit'] == '' for row in rows))
        self.assertTrue(all(row['sample_origin'] == 'SIMULATED' for row in rows))

    async def test_bounded_browse_and_unconfirmed_read_block(self):
        await self.driver.connect()
        result = await self.driver.browse(self.lab.root_node_id, max_depth=2, max_nodes=3)
        self.assertLessEqual(len(result['nodes']), 3)
        self.assertTrue(result['truncated'])
        self.assertTrue(result['read_only'])
        root_only = await self.driver.browse(self.lab.root_node_id, max_depth=0)
        self.assertEqual(len(root_only['nodes']), 1)
        row = (await self.driver.read_points([point('unknown', 'ns=2;s=Unknown')]))[0]
        self.assertEqual(row['quality'], 'bad')
        self.assertIn('not been confirmed', row['error'])
        for args in ({'max_depth': 6}, {'max_nodes': 0}, {'max_nodes': 501}):
            with self.assertRaises(ConfigurationError):
                await self.driver.browse(self.lab.root_node_id, **args)

    async def test_actual_server_refuses_write_and_adapter_exposes_no_write_api(self):
        await self.driver.connect()
        # An external native UA client can attempt writes; the lab refuses them.
        from asyncua import ua
        node = self.driver._client.get_node(self.lab.nodes['Zero'].nodeid)
        with self.assertRaises(ua.UaStatusCodeError):
            await node.write_value(111.0)
        row = (await self.driver.read_points([point('zero', node.nodeid.to_string())]))[0]
        self.assertEqual(row['value'], 0)
        self.assertFalse(any(name in dir(self.driver) for name in ('write', 'write_points', 'set_values', 'call')))

    async def test_wrong_certificate_expired_trust_and_mismatched_uri_fail(self):
        for label, extra in [('wrong', {}), ('expired', {'expired': True})]:
            certificate, _ = make_certificate(self.folder.name, label, SERVER_URI, server=True, **extra)
            candidate = OPCUADriver({**self.lab.config, 'server_certificate': certificate, 'timeout': 0.5})
            try:
                with self.subTest(label=label), self.assertRaises((ConfigurationError, DriverError)):
                    await candidate.connect()
                self.assertFalse(candidate.connected)
            finally:
                await candidate.disconnect()
        candidate = OPCUADriver({**self.lab.config, 'server_application_uri': 'urn:untrusted:other'})
        with self.assertRaises(ConfigurationError):
            await candidate.connect()

    async def test_disconnect_and_explicit_reconnect_restore_fresh_reading(self):
        await self.driver.connect()
        node_id = self.lab.nodes['Zero'].nodeid.to_string()
        await self.driver.disconnect()
        row = (await self.driver.read_points([point('zero', node_id)]))[0]
        self.assertEqual(row['quality'], 'bad')
        self.assertIsNone(row['value'])
        await self.driver.connect()
        row = (await self.driver.read_points([point('zero', node_id)]))[0]
        self.assertEqual(row['quality'], 'good')
        self.assertEqual(row['value'], 0)

    async def test_actual_server_interruption_restart_and_explicit_retry(self):
        await self.driver.connect()
        self.driver.timeout = 0.5
        pt = point('zero', self.lab.nodes['Zero'].nodeid.to_string())
        before = (await self.driver.read_points([pt]))[0]
        await self.lab.stop()
        stopped = (await self.driver.read_points([pt]))[0]
        self.assertEqual(stopped['quality'], 'bad')
        self.assertIsNone(stopped['value'])
        self.assertFalse(self.driver.connected)
        await self.lab.start()
        await self.driver.connect()
        after = (await self.driver.read_points([pt]))[0]
        self.assertEqual(after['quality'], 'good')
        self.assertEqual(after['value'], 0)
        self.assertGreater(after['source_timestamp'], before['source_timestamp'])


class UATransportFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_unresponsive_loopback_peer_times_out_without_retry_flood(self):
        accepted = []
        async def stalled(reader, writer):
            accepted.append(writer)
            try:
                await reader.read()
            finally:
                writer.close()
        server = await asyncio.start_server(stalled, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        driver = OPCUADriver({'simulation': True, 'endpoint': f'opc.tcp://127.0.0.1:{port}/',
            'security_policy': 'NoSecurity', 'security_mode': 'None', 'allow_insecure_lab': True, 'timeout': 0.1})
        before = time.monotonic()
        try:
            with self.assertRaises(DriverError):
                await driver.connect()
            self.assertLess(time.monotonic() - before, 1.5)
            self.assertFalse(driver.connected)
            self.assertEqual(len(accepted), 1)
        finally:
            await driver.disconnect()
            for writer in accepted:
                writer.close()
            server.close()
            await server.wait_closed()

    async def test_wrong_server_security_policy_fails_without_downgrade(self):
        with tempfile.TemporaryDirectory(prefix='ecm-opc-policy-') as folder:
            async with OPCLabServer(folder, secure=False) as lab:
                server_cert, _ = make_certificate(folder, 'pin', SERVER_URI, server=True)
                client_cert, client_key = make_certificate(folder, 'client', 'urn:ecm:local-lab:client')
                driver = OPCUADriver({'simulation': True, 'endpoint': lab.endpoint, 'timeout': 0.5,
                    'server_application_uri': SERVER_URI, 'server_certificate': server_cert,
                    'client_certificate': client_cert, 'client_private_key': client_key})
                try:
                    with self.assertRaises(DriverError):
                        await driver.connect()
                    self.assertFalse(driver.connected)
                    self.assertEqual(driver.security_policy, 'Basic256Sha256')
                finally:
                    await driver.disconnect()


class DAMockTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_mock_contract_preserves_item_false_zero_quality_and_time(self):
        items = {'SimChannel.LabUnitA.M1.1': {'raw_value': False, 'raw_type': 'Boolean', 'quality': 192,
                                        'source_timestamp': '2026-10-09T08:00:00+08:00'},
                 'SimChannel.LabUnitA.VD100': {'raw_value': 0.0, 'raw_type': 'Float32', 'quality': 192},
                 'SimChannel.LabUnitA.Bad': {'raw_value': 7, 'raw_type': 'Int16', 'quality': 0},
                 'SimChannel.LabUnitA.Uncertain': {'raw_value': 1, 'raw_type': 'Int16', 'quality': 64}}
        driver = OPCDABridgeDriver({'simulation': True, 'mock_items': items})
        await driver.connect()
        rows = await driver.read_points([{'id': identity, 'unit': '', 'mapping': {'item_id': identity}} for identity in items])
        self.assertIs(rows[0]['raw_value'], False)
        self.assertEqual(rows[0]['value'], 0)
        self.assertEqual(rows[0]['source_timestamp'], '2026-10-09T00:00:00.000Z')
        self.assertEqual(rows[1]['value'], 0)
        self.assertIsNone(rows[1]['source_timestamp'])
        self.assertEqual(rows[2]['quality'], 'bad')
        self.assertIsNone(rows[2]['value'])
        self.assertEqual(rows[3]['quality'], 'uncertain')
        self.assertTrue(all(row['source_type'] == 'opc_da_mock' for row in rows))
        self.assertEqual((await driver.health_check())['com_dcom_status'], 'BLOCKED')
        await driver.disconnect()

    async def test_real_com_production_and_nonmock_modes_are_blocked(self):
        for config in ({'simulation': False, 'authorized': True}, {'simulation': True, 'bridge_mode': 'com'}):
            with self.assertRaises(ConfigurationError):
                OPCDABridgeDriver(config)
        self.assertFalse(hasattr(OPCDABridgeDriver, 'write'))

    async def test_mock_timeout_disconnect_unknown_and_recovery(self):
        driver = OPCDABridgeDriver({'simulation': True, 'timeout': 0.05, 'mock_delay': 0.1,
            'mock_items': {'x': {'raw_value': 0, 'raw_type': 'Int16', 'quality': 192}}})
        pt = {'id': 'x', 'mapping': {'item_id': 'x'}}
        await driver.connect()
        self.assertEqual((await driver.read_points([pt]))[0]['quality'], 'bad')
        driver.delay = 0
        self.assertEqual((await driver.read_points([pt]))[0]['value'], 0)
        await driver.disconnect()
        self.assertEqual((await driver.read_points([pt]))[0]['quality'], 'bad')
        await driver.connect()
        self.assertEqual((await driver.read_points([pt]))[0]['quality'], 'good')
        unknown = {'id': 'unknown', 'mapping': {'item_id': 'not-confirmed'}}
        self.assertEqual((await driver.read_points([unknown]))[0]['quality'], 'bad')


if __name__ == '__main__':
    unittest.main()
