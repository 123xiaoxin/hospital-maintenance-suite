"""Plugin cutover grants a single condition-data write owner; legacy rollback works."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import Server
from workbench import Workbench


class ECMOwnershipTests(unittest.TestCase):
    def test_plugin_blocks_legacy_condition_writes_and_rollback_restores_them(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp)/'records.sqlite3'
            store = Workbench(db)
            store.upsert({'revision': 0, 'collection': 'devices', 'record': {'name': 'Test AHU', 'code': 'AHU-TEST', 'status': '在用'}})
            store.close()
            server = Server(('127.0.0.1', 0), db)
            server.ecm.enabled = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}'
            try:
                with urlopen(url+'/api/state') as response:
                    state = json.load(response)
                body = {'revision': state['revision'], 'csv': 'device_id,timestamp,point,value,unit\nAHU-TEST,2026-10-08T00:00:00Z,temperature,0,C'}
                def post(route, data):
                    request = Request(url+route, data=json.dumps(data).encode(), headers={'Content-Type': 'application/json', 'X-Workbench-Token': server.token})
                    with urlopen(request) as response:
                        return json.load(response)
                with self.assertRaises(HTTPError) as rejected:
                    post('/api/field/import', body)
                self.assertEqual(rejected.exception.code, 409)
                self.assertEqual(json.load(rejected.exception)['code'], 'ecm_owns_field_data')
                result = post('/api/records', {'revision': state['revision'], 'collection': 'devices', 'record': {'name': 'Another business asset', 'code': 'BUSINESS-2', 'status': '在用'}})
                server.ecm.enabled = False
                body['revision'] = result['revision']
                self.assertEqual(post('/api/field/import', body)['imported'], 1)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == '__main__':
    unittest.main()
