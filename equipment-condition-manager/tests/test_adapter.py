import io
import json
import unittest
from unittest.mock import Mock
from urllib.error import URLError

from integrations.maintenance_workbench.adapter import ECMAdapter, ECMUnavailable, _NoRedirect


class AdapterTests(unittest.TestCase):
    def test_reject_remote_credentials_or_paths(self):
        for url in ('http://192.0.2.1:8767', 'https://127.0.0.1:8767', 'http://localhost:8767',
                    'http://127.0.0.1:8767/api', 'http://user:pass@127.0.0.1:8767', 'http://127.0.0.1:8767?x=1'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                ECMAdapter(url)

    def test_disabled_adapter_does_not_contact_service(self):
        adapter = ECMAdapter()
        adapter._opener = Mock()
        self.assertFalse(adapter.status()['online'])
        with self.assertRaises(ECMUnavailable):
            adapter.get('/devices')
        adapter._opener.open.assert_not_called()

    def test_client_is_versioned_get_without_management_token(self):
        adapter = ECMAdapter(enabled=True)
        adapter._opener = Mock()
        adapter._opener.open.return_value = io.BytesIO(b'{"items":[]}')
        self.assertEqual(adapter.get('/devices', {'limit': 20}), {'items': []})
        request = adapter._opener.open.call_args.args[0]
        self.assertEqual(request.method, 'GET')
        self.assertEqual(request.full_url, 'http://127.0.0.1:8767/api/v1/devices?limit=20')
        self.assertFalse(any('token' in key.lower() for key in request.headers))
        self.assertLessEqual(adapter._opener.open.call_args.kwargs['timeout'], 2)

    def test_route_allowlist_rejects_mutation_and_traversal(self):
        adapter = ECMAdapter(enabled=True)
        for path in ('/session', '/shutdown', '/collector/start', '/imports/commit', '/devices?url=x',
                     '/devices/../sources', '/devices/%2e%2e/points', '//192.0.2.1/health'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                adapter.get(path)

    def test_unicode_stable_ids_are_encoded(self):
        adapter = ECMAdapter(enabled=True)
        adapter._opener = Mock()
        adapter._opener.open.return_value = io.BytesIO(b'{"items":[]}')
        adapter.get('/devices/机组-1/points')
        self.assertIn('%E6%9C%BA', adapter._opener.open.call_args.args[0].full_url)

    def test_timeout_is_explicit_offline_and_does_not_fake_readings(self):
        adapter = ECMAdapter(enabled=True)
        adapter._opener = Mock()
        adapter._opener.open.side_effect = URLError('timeout')
        self.assertFalse(adapter.status()['online'])
        field = adapter.field()
        self.assertTrue(field['serviceUnavailable'])
        self.assertEqual(field['samples'], [])
        self.assertIn('暂不可用', field['error'])

    def test_wrong_application_fails_health_check(self):
        adapter = ECMAdapter(enabled=True)
        adapter.get = Mock(return_value={'ok': True, 'application': 'some-other-service'})
        self.assertFalse(adapter.status()['online'])

    def test_redirect_is_never_followed(self):
        with self.assertRaises(ECMUnavailable):
            _NoRedirect().redirect_request(None, None, 302, '', {}, 'http://192.0.2.1/')

    def test_invalid_plugin_configuration_keeps_explicit_offline_without_requests(self):
        adapter = ECMAdapter(enabled=True)
        adapter.configuration_error = '配置地址无效'
        adapter._opener = Mock()
        self.assertFalse(adapter.status()['online'])
        self.assertTrue(adapter.field()['serviceUnavailable'])
        adapter._opener.open.assert_not_called()

    def test_stable_asset_link_and_quality_preserved_in_field_bridge(self):
        adapter = ECMAdapter(enabled=True)
        def fake(path, query=None):
            data = {'/devices': {'items': [{'id':'MON-1','name':'设备'}]},
                    '/asset-links': {'items': [{'device_id':'MON-1','system':'maintenance_workbench','asset_id':'ASSET-001'}]},
                    '/devices/MON-1/points': {'items': [{'id':'PT-1','name':'温度'}]},
                    '/points/PT-1/latest': {'reading': {'observed_at':'2026-10-08T08:00:00Z','quality':'bad','value':None}},
                    '/points/PT-1/readings': {'items':[{'observed_at':'2026-10-08T08:00:00Z','quality':'bad','value':None,'unit':'degC'}],'total':1},
                    '/observations': {'items':[{'id':'OBS-1','device_id':'MON-1','phenomenon':'断线'}]}}
            if path.endswith('/readings'):
                self.assertEqual(query['downsample'], 800)
                self.assertIn('start', query)
            return data[path]
        adapter.get = Mock(side_effect=fake)
        result = adapter.field(hours=24)
        self.assertFalse(result['serviceUnavailable'])
        self.assertEqual(result['notes'][0]['deviceId'], 'ASSET-001')
        self.assertIsNone(result['samples'][0]['value'])
        self.assertEqual(result['samples'][0]['quality'], 'bad')
        self.assertEqual(result['points'], ['PT-1'])


if __name__ == '__main__':
    unittest.main()
