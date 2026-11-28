"""Actual encrypted loopback UA through HTTP, Collector and persistent SQLite."""
import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ecm.drivers.base import DriverError
from ecm.drivers.opc_ua import OPCUADriver
from ecm.server import Server
from ecm.storage import Store
from scripts.opc_lab_server import OPCLabServer


class OPCApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='ecm-opc-api-')
        self.db_path = Path(self.folder.name) / 'ecm.sqlite3'
        self.lab = await OPCLabServer(Path(self.folder.name) / 'certificates').start()
        self.server = Server(('127.0.0.1', 0), self.db_path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/api/v1/'
        await self.call('devices', {'id': 'UA-LAB', 'name': 'Encrypted local UA laboratory'})
        await self.call('sources', {'id': 'UA-SOURCE', 'device_id': 'UA-LAB', 'driver_id': 'opc_ua',
            'config': self.lab.config, 'enabled': True, 'authorized': True,
            'interval_seconds': 1, 'timeout_seconds': 1})
        for name, node in self.lab.nodes.items():
            native = node.nodeid.to_string()
            await self.call('points', {'id': 'UA-' + name, 'device_id': 'UA-LAB', 'source_id': 'UA-SOURCE',
                'name': name, 'quantity': 'unknown', 'unit': '',
                'mapping': {'node_id': native, 'native_tag': native, 'semantic_status': 'UNVERIFIED'}})

    async def asyncTearDown(self):
        await asyncio.to_thread(self.server.shutdown)
        self.server.server_close()
        self.thread.join()
        await self.lab.stop()
        self.folder.cleanup()

    async def call(self, path, body=None, token=True):
        def invoke():
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['X-ECM-Token'] = self.server.token
            data = None if body is None else json.dumps(body).encode('utf-8')
            request = Request(self.url + path, data=data, headers=headers)
            try:
                with urlopen(request, timeout=12) as response:
                    return json.load(response)
            except HTTPError as error:
                error.add_note(error.read().decode('utf-8'))
                error.close()
                raise
        return await asyncio.to_thread(invoke)

    async def collect(self):
        return await self.call('collector/run', {'source_id': 'UA-SOURCE'})

    async def history(self, name):
        return (await self.call('points/UA-' + name + '/readings'))['items']

    async def test_real_encrypted_api_collection_preserves_scalar_false_zero_type_quality_and_source_time(self):
        result = await self.collect()
        # Bad and unsupported String are deliberately real fixture failures.
        self.assertEqual(result['sources']['UA-SOURCE']['reading_count'], 6)
        values = {name: (await self.history(name))[0] for name in self.lab.nodes}
        self.assertEqual(values['Zero']['value'], 0)
        self.assertIs(values['False']['raw_value'], False)
        self.assertEqual(values['False']['value'], 0)
        self.assertAlmostEqual(values['Scalar']['value'], 18.6, places=4)
        self.assertEqual(values['Scalar']['raw_type'], 'Float')
        self.assertEqual(values['False']['raw_type'], 'Boolean')
        self.assertEqual(values['Bad']['quality'], 'bad')
        self.assertIsNone(values['Bad']['value'])
        self.assertEqual(values['Uncertain']['quality'], 'uncertain')
        self.assertEqual(values['Text']['quality'], 'bad')
        self.assertTrue(all(row['source_timestamp'].endswith('Z') for row in values.values()))
        self.assertTrue(all(row['sample_origin'] == 'SIMULATED' and row['semantic_status'] == 'UNVERIFIED'
                            and row['unit'] == '' for row in values.values()))
        with Store(self.db_path) as store:
            self.assertEqual(store.db.execute('SELECT count(*) FROM reading_metadata').fetchone()[0], 6)
            self.assertEqual(store.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    async def test_actual_stop_restart_records_null_bad_and_recovers_fresh_source_timestamp(self):
        await self.collect()
        before = (await self.history('Zero'))[0]
        await self.lab.stop()
        result = await self.collect()
        self.assertEqual(result['sources']['UA-SOURCE']['status'], 'failed')
        failed = (await self.history('Zero'))[-1]
        self.assertEqual(failed['quality'], 'bad')
        self.assertIsNone(failed['value'])
        self.assertIsNone(failed['source_timestamp'])
        await self.lab.start()
        await self.collect()
        history = await self.history('Zero')
        recovered = history[-1]
        self.assertEqual(len(history), 3)
        self.assertEqual(recovered['quality'], 'good')
        self.assertEqual(recovered['value'], 0)
        self.assertGreater(recovered['source_timestamp'], before['source_timestamp'])
        self.assertEqual(history[0], before)

    async def test_real_http_browse_is_bounded_and_requires_enabled_authorized_source_and_token(self):
        result = await self.call('opc/browse', {'source_id': 'UA-SOURCE',
            'root_node_id': self.lab.root_node_id, 'max_depth': 1, 'max_nodes': 3})
        self.assertEqual(len(result['nodes']), 3)
        self.assertTrue(result['truncated'])
        self.assertTrue(result['read_only'])
        self.assertFalse(result['production_enabled'])
        self.assertEqual(result['nodes'][0]['node_id'], self.lab.root_node_id)
        with self.assertRaises(HTTPError) as denied:
            await self.call('opc/browse', {'source_id': 'UA-SOURCE',
                'root_node_id': self.lab.root_node_id}, token=False)
        self.assertEqual(denied.exception.code, 403)
        await self.call('sources/UA-SOURCE/disable', {})
        with self.assertRaises(HTTPError) as denied:
            await self.call('opc/browse', {'source_id': 'UA-SOURCE', 'root_node_id': self.lab.root_node_id})
        self.assertEqual(denied.exception.code, 400)

    async def test_semantics_review_creates_new_history_version_without_reinterpreting_unknown_float(self):
        await self.collect()
        before = (await self.history('Scalar'))[0]
        reviewed = await self.call('points/UA-Scalar/semantics', {
            'expected_mapping_version': 1, 'status': 'VERIFIED', 'reviewer': 'Local acceptance fixture',
            'semantic_key': 'lab.scalar.temperature', 'quantity': 'temperature', 'unit': 'degC',
            'evidence': ['Explicit simulation fixture interpretation; no physical sensor calibration claim']})
        self.assertEqual(reviewed['mapping_version'], 2)
        self.assertEqual((await self.history('Scalar'))[0], before)
        self.assertEqual(before['semantic_status'], 'UNVERIFIED')
        self.assertEqual(before['unit'], '')
        await self.collect()
        after = (await self.history('Scalar'))[-1]
        self.assertEqual(after['mapping_version'], 2)
        self.assertEqual(after['semantic_status'], 'VERIFIED')
        self.assertEqual(after['unit'], 'degC')
        self.assertEqual(after['sample_origin'], 'SIMULATED')
        self.assertEqual((await self.call('points/UA-Scalar/semantics'))['items'][0]['unit'], '')

    async def test_source_api_rejects_remote_dns_production_and_security_downgrade_before_connect(self):
        changes = [{'endpoint': 'opc.tcp://192.0.2.123:4840/'},
                   {'endpoint': 'opc.tcp://localhost:4840/'}, {'simulation': False},
                   {'security_policy': 'NoSecurity', 'security_mode': 'None'}]
        for fields in changes:
            with self.subTest(fields=fields), self.assertRaises(HTTPError) as denied:
                await self.call('sources', {'id': 'REJECTED', 'device_id': 'UA-LAB', 'driver_id': 'opc_ua',
                    'config': {**self.lab.config, **fields}, 'enabled': True, 'authorized': True})
            self.assertEqual(denied.exception.code, 400)
        self.assertEqual(len((await self.call('sources'))['items']), 1)


class UAResourceLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_partial_handshake_closes_real_socket_without_orphan_client_tasks(self):
        accepted, disconnected = [], asyncio.Event()
        async def stall(reader, writer):
            accepted.append(writer)
            try:
                await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()
                disconnected.set()
        listener = await asyncio.start_server(stall, '127.0.0.1', 0)
        port = listener.sockets[0].getsockname()[1]
        driver = OPCUADriver({'simulation': True, 'endpoint': f'opc.tcp://127.0.0.1:{port}/',
            'security_policy': 'NoSecurity', 'security_mode': 'None', 'allow_insecure_lab': True, 'timeout': 3})
        task = asyncio.create_task(driver.connect())
        try:
            while not accepted:
                await asyncio.sleep(0.01)
            client = driver._client
            protocol = client.uaclient.protocol
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(disconnected.wait(), 1)
            self.assertIsNone(driver._client)
            self.assertFalse(driver.connected)
            self.assertIsNone(protocol.transport)
            self.assertTrue(all(getattr(client, name) is None or getattr(client, name).done() for name in
                ('_stale_watchdog_task', '_supervisor_task', '_renew_channel_task')))
        finally:
            await driver.disconnect()
            listener.close()
            await listener.wait_closed()

    async def test_actual_successful_disconnect_joins_all_client_background_tasks(self):
        with tempfile.TemporaryDirectory(prefix='ecm-ua-cleanup-') as folder:
            async with OPCLabServer(folder) as lab:
                driver = OPCUADriver(lab.config)
                await driver.connect()
                client = driver._client
                protocol = client.uaclient.protocol
                tasks = [getattr(client, name) for name in
                         ('_stale_watchdog_task', '_supervisor_task', '_renew_channel_task')]
                self.assertTrue(all(task is not None for task in tasks))
                await driver.disconnect()
                await asyncio.sleep(0.02)
                self.assertTrue(all(task.done() for task in tasks))
                self.assertIsNone(protocol.transport)
                self.assertIsNone(driver._client)
                self.assertFalse(driver.connected)


if __name__ == '__main__':
    unittest.main()
