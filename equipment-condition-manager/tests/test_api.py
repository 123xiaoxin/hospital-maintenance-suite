import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ecm.server import Server
from ecm.storage import Store
from ecm.cli import restore


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'ecm.sqlite3'
        self.server = Server(('127.0.0.1', 0), self.path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def call(self, path, body=None, token=True, headers=None):
        h = {'Content-Type': 'application/json'}
        if token:
            h['X-ECM-Token'] = self.server.token
        h.update(headers or {})
        request = Request(self.url+'/api/v1/'+path, data=json.dumps(body).encode() if body is not None else None, headers=h)
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def test_version_format_host_origin_permissions(self):
        self.assertEqual(self.call('health')['version'], '0.3.0')
        self.assertEqual(self.call('devices'), {'items': []})
        with self.assertRaises(HTTPError) as failure:
            self.call('devices', {'name': 'Forbidden'}, token=False)
        self.assertEqual(failure.exception.code, 403)
        with self.assertRaises(HTTPError) as failure:
            self.call('devices', headers={'Origin': 'https://example.invalid'})
        self.assertEqual(failure.exception.code, 403)
        with self.assertRaises(HTTPError) as failure:
            self.call('health', headers={'Host': 'localhost:9999'})
        self.assertEqual(failure.exception.code, 403)

    def test_csv_preview_atomic_commit_pagination_zero_and_units(self):
        self.call('devices', {'id': 'D1', 'code': 'AHU-1', 'name': 'AHU'})
        csv = 'device_id,timestamp,point,value,unit\nAHU-1,2026-10-08T08:00:00+08:00,Temperature,0,C\nAHU-1,2026-10-08T09:00:00+08:00,Temperature,20,C'
        preview = self.call('imports/preview', {'csv': csv})
        self.assertTrue(preview['can_commit'])
        self.assertEqual(self.call('summary')['readings'], 0)
        self.assertEqual(self.call('imports/commit', {'preview_id': preview['preview_id']})['imported'], 2)
        self.assertTrue(self.call('imports/commit', {'preview_id': preview['preview_id']})['repeated'])
        point = self.call('devices/D1/points')['items'][0]
        history = self.call('points/'+point['id']+'/readings?limit=1&offset=0')
        self.assertEqual(history['total'], 2)
        self.assertEqual(history['items'][0]['value'], 0)
        with urlopen(self.url+'/api/v1/points/'+point['id']+'/export?limit=1&offset=1') as response:
            exported = response.read().decode('utf-8-sig')
        self.assertEqual(len(exported.strip().splitlines()), 3)
        invalid = self.call('imports/preview', {'csv': csv.replace(',20,C', ',20,F')})
        self.assertFalse(invalid['can_commit'])

    def test_bad_request_not_found_quality_stale_and_asset_link(self):
        self.call('devices', {'id': 'D1', 'name': 'AHU'})
        self.call('sources', {'id': 'S1', 'device_id': 'D1', 'driver_id': 'modbus_tcp', 'config': {'host': '127.0.0.1', 'simulation': True},
                              'enabled': False, 'authorized': False, 'interval_seconds': 1})
        self.call('points', {'id': 'P1', 'device_id': 'D1', 'source_id': 'S1', 'name': 'Temperature', 'unit': 'C'})
        with Store(self.path) as store:
            store.insert_readings([{'device_id': 'D1', 'point_id': 'P1', 'source_id': 'S1', 'source_type': 'modbus_tcp',
                                    'value': 10, 'unit': 'C', 'quality': 'good', 'observed_at': '2020-01-01T00:00:00Z', 'idempotency_key': 'original'}])
        latest = self.call('points/P1/latest')['reading']
        self.assertEqual(latest['quality'], 'stale')
        self.assertEqual(latest['stored_quality'], 'good')
        self.call('asset-links', {'device_id': 'D1', 'asset_id': 'stable-asset'})
        self.assertEqual(len(self.call('asset-links')['items']), 1)
        with self.assertRaises(HTTPError) as failure:
            self.call('sources/S1/enable', {})
        self.assertEqual(failure.exception.code, 400)
        with self.assertRaises(HTTPError) as failure:
            self.call('devices/missing')
        self.assertEqual(failure.exception.code, 404)
        with self.assertRaises(HTTPError) as failure:
            self.call('points/P1/readings?limit=-1')
        self.assertEqual(failure.exception.code, 400)

    def test_consistent_backup_restoration(self):
        self.call('devices', {'id': 'D1', 'name': 'AHU'})
        with urlopen(self.url+'/api/v1/backup') as response:
            backup = Path(self.temp.name)/'saved.sqlite3'
            backup.write_bytes(response.read())
        recovered = Path(self.temp.name)/'restored.sqlite3'
        self.assertEqual(restore(backup, recovered)['integrity'], 'ok')
        with Store(recovered) as store:
            self.assertEqual(store.devices()[0]['id'], 'D1')
            self.assertTrue(store.integrity()['ok'])
        with self.assertRaises(ValueError):
            restore(backup, recovered)


if __name__ == '__main__':
    unittest.main()
