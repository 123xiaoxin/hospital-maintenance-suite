"""Discovery describes evidence; it must not accidentally access an industrial network."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from ecm.discovery.engine import Engine
from ecm.discovery.interfaces import local_interfaces, WINDOWS_SCRIPT


class DiscoveryTests(unittest.TestCase):
    def test_provider_registry_is_open_and_unsupported_is_explicit(self):
        engine = Engine()
        listing = {item['provider_id']: item for item in engine.providers()}
        self.assertTrue(listing['simulation_honeywell']['available'])
        self.assertFalse(listing['honeywell_c_bus']['available'])
        self.assertTrue(all(not item['active_discovery'] for item in listing.values()))
        with self.assertRaisesRegex(ValueError, '尚未获得'):
            engine.run('honeywell_c_bus', {'authorized': True})
        engine.register('custom', lambda _: {'source_key': 'custom', 'provider_id': 'custom',
            'mode': 'offline', 'discovered_at': '2026-10-08T00:00:00Z', 'records': [],
            'relationships': [], 'points': [], 'samples': [], 'raw_evidence': {}})
        self.assertEqual(engine.run('custom')['source_key'], 'custom')
        with self.assertRaises(ValueError):
            engine.register('custom', lambda _: {})

    def test_simulation_counts_multicontroller_point_ownership_and_unknown(self):
        result = Engine().run('simulation_honeywell')
        identified = [node for node in result['records'] if node['identification_status'] == 'identified']
        self.assertEqual(sum(node['kind'] == 'controller' for node in identified), 3)
        self.assertEqual(sum(node['kind'] == 'equipment' for node in identified), 5)
        self.assertEqual(sum(node['kind'] == 'gateway' for node in identified), 1)
        self.assertEqual(sum(node['kind'] == 'channel' for node in identified), 2)
        self.assertEqual(len(result['points']), 35)
        self.assertFalse(result['samples'])
        self.assertTrue(any(node['identification_status'] == 'unknown' and node['evidence'] for node in result['records']))
        self.assertTrue(any(edge['confirmation_status'] == 'unknown' for edge in result['relationships']))
        self.assertFalse(any(edge['confirmation_status'] == 'confirmed' for edge in result['relationships']))
        controls = [edge for edge in result['relationships'] if edge['relation_type'] == 'controls']
        self.assertGreater(sum(edge['source_external_id'] == 'xl50-1' for edge in controls), 1)
        self.assertEqual(len({edge['source_external_id'] for edge in controls if edge['target_external_id'] == 'or-02'}), 2)
        room2_alarm = next(point for point in result['points'] if point['external_id'] == 'or-02.alarm')
        self.assertEqual(room2_alarm['controller_external_id'], 'xl50-2')

    def test_repeat_discovery_has_stable_source_and_identity(self):
        a, b = Engine().run('simulation_honeywell'), Engine().run('simulation_honeywell')
        self.assertEqual(a['source_key'], b['source_key'])
        self.assertEqual([record['external_id'] for record in a['records']], [record['external_id'] for record in b['records']])
        with self.assertRaises(ValueError):
            Engine().run('simulation_honeywell', {'site_id': '../outside'})

    def test_local_interfaces_parse_mask_gateway_status_without_opening_ports(self):
        runner = Mock(return_value=SimpleNamespace(stdout=json.dumps([{'interface_index': 7, 'name': 'Ethernet',
            'status': 'Up', 'addresses': [{'ip': '192.0.2.44', 'prefix_length': 24, 'state': 'Preferred'},
                                        {'ip': '2001:db8::7', 'prefix_length': 64}],
            'gateways': ['192.0.2.1', None]}])))
        enumerator = Mock(return_value=[SimpleNamespace(device='COM5', description='USB RS485', hwid='example')])
        result = local_interfaces(runner=runner, serial_enumerator=enumerator)
        self.assertEqual(result['network'][0]['netmask'], '255.255.255.0')
        self.assertEqual(result['network'][0]['gateway'], '192.0.2.1')
        self.assertEqual(result['network'][0]['status'], 'Up')
        self.assertEqual(result['serial'][0]['port'], 'COM5')
        self.assertFalse(result['serial'][0]['opened'])
        self.assertFalse(result['industrial_traffic_sent'])
        self.assertFalse(result['errors'])
        self.assertEqual(runner.call_args.args[0][-1], WINDOWS_SCRIPT)
        self.assertNotIn('CimSession', WINDOWS_SCRIPT)
        self.assertNotIn('Test-NetConnection', WINDOWS_SCRIPT)

    def test_local_interface_failure_is_visible_and_serial_still_enumerated(self):
        result = local_interfaces(runner=Mock(side_effect=OSError('denied')), serial_enumerator=lambda: [])
        self.assertFalse(result['network'])
        self.assertEqual(result['errors'][0]['provider'], 'windows_network')

    def test_known_gateway_retains_claims_no_probe_or_inferred_equipment(self):
        with patch('socket.socket', side_effect=AssertionError('network access forbidden')):
            result = Engine().run('known_gateway', {'gateway_id': 'bna-configured', 'address': '192.0.2.1',
                'manufacturer': 'Honeywell', 'model': 'BNA-2CS', 'protocol': 'excel5000_c_bus',
                'channels': [{'channel_id': 'ch1'}, {'channel_id': 'ch2'}]})
        self.assertEqual(len(result['records']), 3)
        self.assertFalse(any(record['kind'] == 'equipment' for record in result['records']))
        self.assertTrue(all(record['identification_status'] == 'unknown' for record in result['records']))
        self.assertFalse(result['raw_evidence']['industrial_traffic_sent'])

    def test_known_modbus_static_config_and_mapping_no_network(self):
        config = {'source_key': 'manual:modbus1', 'driver_config': {'simulation': False, 'host': '192.0.2.2'},
            'records': [{'external_id': 'ahu', 'kind': 'equipment', 'name': 'known AHU'},
                        {'external_id': 'temp', 'kind': 'point', 'name': 'temperature'}],
            'points': [{'external_id': 'temp', 'equipment_external_id': 'ahu', 'name': 'temperature',
                        'user_address': '40001', 'unit': 'degC', 'mapping': {'function_code': 3,
                        'address': 40001, 'address_base': 40001, 'data_type': 'int16', 'scale': 0.1}}]}
        with patch('socket.socket', side_effect=AssertionError('no network')):
            result = Engine().run('modbus_known', config)
        self.assertEqual(result['mode'], 'known_protocol')
        self.assertFalse(result['records'][0]['metadata']['config']['authorized'])
        self.assertFalse(result['samples'])
        config['records'][0]['model'] = 'BNA-2CS'
        with self.assertRaisesRegex(ValueError, 'C-Bus'):
            Engine().run('modbus_known', config)
        config['records'][0].pop('model')
        config['records'].append({'external_id': 'ctrl', 'kind': 'controller', 'name': 'DDC', 'model': 'XL50A-UPC'})
        with self.assertRaisesRegex(ValueError, 'C-Bus'):
            Engine().run('modbus_known', config)

    def test_active_scan_requests_and_bad_provider_config_are_rejected(self):
        for key in ('scan', 'broadcast', 'probe', 'active_discovery'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                Engine().run('simulation_honeywell', {key: True})
        with self.assertRaises(ValueError):
            Engine().run('no_provider')
        with self.assertRaises(ValueError):
            Engine().run('simulation_honeywell', [])


if __name__ == '__main__':
    unittest.main()
