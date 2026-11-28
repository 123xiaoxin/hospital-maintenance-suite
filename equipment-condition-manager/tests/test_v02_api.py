"""Real HTTP acceptance of the reviewed discovery -> read-only telemetry flow."""
import json
import socket
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ecm.server import Server
from ecm.storage import Store

ROOT = Path(__file__).resolve().parents[1]


class V02ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'ecm.sqlite3'
        self.start_server()

    def start_server(self):
        self.server = Server(('127.0.0.1', 0), self.path)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/api/v1/'

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def tearDown(self):
        self.stop_server()
        self.temp.cleanup()

    def call(self, path, body=None, token=True):
        headers = {'Content-Type':'application/json'}
        if token:
            headers['X-ECM-Token'] = self.server.token
        request = Request(self.url+path, headers=headers,
                          data=None if body is None else json.dumps(body).encode())
        try:
            with urlopen(request, timeout=10) as response:
                return json.load(response)
        except HTTPError as error:
            error.add_note(error.read().decode('utf-8'))
            error.close()
            raise

    def rejected(self, path, body, code=400, token=True):
        with self.assertRaises(HTTPError) as error:
            self.call(path, body, token)
        self.assertEqual(error.exception.code, code)
        error.exception.close()

    def discover(self):
        return self.call('discovery/run', {'provider_id':'simulation_honeywell'})

    def adopt(self):
        result = self.discover()
        return self.call('discovery/batches/'+result['batch_id']+'/adopt', {'confirm_relationships':True})

    def collect(self):
        return self.call('simulation/collect', {'authorized':True})

    def test_discovery_is_review_only_and_requires_local_management_session(self):
        self.rejected('discovery/run', {'provider_id':'simulation_honeywell'}, 403, token=False)
        result = self.discover()
        self.assertEqual(result['mode'], 'simulation')
        self.assertEqual(len(result['points']), 35)
        self.assertEqual(len([n for n in result['records'] if n['kind']=='equipment']), 5)
        self.assertEqual(result['samples'], [])
        self.assertEqual(self.call('devices')['items'], [])
        self.assertEqual(self.call('summary')['readings'], 0)
        records = self.call('discovery/records?batch_id='+result['batch_id'])['items']
        self.assertTrue(all(n['candidate_status']=='pending' for n in records))
        self.assertTrue(any(n['identification_status']=='unknown' and n['evidence'] for n in records))
        self.rejected('simulation/collect', {'authorized':True})

    def test_review_adoption_repeat_and_unknown_relationship_are_preserved(self):
        adopted = self.adopt()
        self.assertEqual(adopted['devices_added'], 5)
        self.assertEqual(adopted['points_added'], 35)
        self.assertEqual(adopted['pending_records'], 1)
        topology = self.call('topology')
        self.assertEqual(topology['summary']['gateways'], 1)
        self.assertEqual(topology['summary']['channels'], 2)
        controllers = [n for n in topology['nodes'] if n['kind']=='controller' and n['identification_status']=='identified']
        self.assertEqual(len(controllers), 3)
        self.assertTrue(all(n['confirmed'] for n in controllers))
        unknowns = [n for n in topology['nodes'] if n['identification_status']=='unknown']
        self.assertTrue(all(not n['confirmed'] for n in unknowns))
        controls = [r for r in topology['relationships'] if r['relation_type']=='controls']
        self.assertTrue(any(r['confirmation_status']=='unknown' for r in controls))
        self.assertTrue(any(sum(x['target_id']==r['target_id'] for x in controls if x['confirmation_status']=='confirmed')>=2 for r in controls))
        self.assertTrue(all(not s['enabled'] and not s['authorized'] for s in self.call('sources')['items']))
        repeated = self.adopt()
        self.assertEqual(repeated['devices_added'], 0)
        self.assertEqual(repeated['points_added'], 0)
        self.assertEqual(len(self.call('topology')['nodes']), len(topology['nodes']))
        self.assertEqual(self.call('summary')['readings'], 0)

    def test_simulated_values_pause_and_resume_quality_history_and_four_states(self):
        self.adopt()
        equipment = next(n for n in self.call('topology')['nodes'] if n['kind']=='equipment')
        route = 'topology/nodes/'+equipment['id']
        detail = self.call(route)
        self.assertEqual(detail['states'], {'registered':True,'discovered':True,'online':False,'condition_valid':False,'raw_data_available':False,'mode':'simulation'})
        self.rejected('simulation/collect', {})
        self.assertEqual(self.call('summary')['readings'], 0)
        self.assertEqual(self.collect()['source_count'], 5)
        detail = self.call(route)
        self.assertEqual(len(detail['points']), 7)
        self.assertTrue(detail['states']['online'] and detail['states']['raw_data_available'])
        self.assertFalse(detail['states']['condition_valid'])
        self.assertTrue(all(r['data_mode']=='simulation' and r['quality']=='good' for r in detail['latest'].values()))
        self.assertTrue(any(r['value']==0 for r in detail['latest'].values()))
        topology = self.call('topology')
        unknown = next(n for n in topology['nodes'] if n['kind']=='controller' and n['identification_status']=='unknown')
        unknown_detail = self.call('topology/nodes/'+unknown['id'])
        self.assertFalse(unknown_detail['states']['online'] or unknown_detail['states']['condition_valid'])
        controller = next(n for n in topology['nodes'] if n['external_id']=='xl50-2')
        controller_detail = self.call('topology/nodes/'+controller['id'])
        self.assertEqual(len(controller_detail['points']), 8)
        self.assertTrue(all(p['mapping']['controller_external_id']=='xl50-2' for p in controller_detail['points']))
        point = detail['points'][0]
        node = next(n for n in self.call('topology')['nodes'] if n.get('point_id')==point['id'])
        self.assertTrue(node['user_address'] and node['object_type'])
        self.assertEqual(len(self.call('topology/nodes/'+node['id'])['points']), 1)
        self.call('simulation/stop', {})
        paused = self.call(route)
        self.assertFalse(paused['states']['online'] or paused['states']['condition_valid'])
        self.assertTrue(all(r['quality']=='stale' and r['stored_quality']=='good' for r in paused['latest'].values()))
        self.rejected('collector/run', {})
        self.assertEqual(self.call('summary')['readings'], 35)
        self.collect()
        self.assertTrue(self.call(route)['states']['raw_data_available'])
        self.assertFalse(self.call(route)['states']['condition_valid'])
        self.assertEqual(self.call('points/'+point['id']+'/readings')['total'], 2)
        self.assertEqual(self.call('summary')['readings'], 70)

    def test_scheduler_skips_paused_simulation_without_bad_or_fake_samples(self):
        self.adopt()
        self.collect()
        with Store(self.path) as store:
            for source in store.sources():
                store.save_source(dict(source, interval_seconds=.1))
        self.call('collector/start', {})
        deadline = time.monotonic()+3
        while self.call('summary')['readings']<=35 and time.monotonic()<deadline:
            time.sleep(.05)
        self.call('simulation/stop', {})
        time.sleep(.3)  # Allow any read that started before pause to finish.
        before = self.call('summary')['readings']
        time.sleep(.35)
        self.assertEqual(self.call('summary')['readings'], before)
        self.call('simulation/start', {})
        deadline = time.monotonic()+3
        while self.call('summary')['readings']<=before and time.monotonic()<deadline:
            time.sleep(.05)
        self.assertGreater(self.call('summary')['readings'], before)
        self.call('collector/stop', {})

    def test_empty_or_unmapped_sources_cannot_start_collector(self):
        self.rejected('collector/start', {})
        self.rejected('collector/run', {})
        self.call('devices', {'id':'unmapped','name':'No mapped point'})
        self.call('sources', {'id':'unmapped-source','device_id':'unmapped','driver_id':'modbus_tcp',
                             'config':{'simulation':True,'host':'127.0.0.1'},'enabled':True,'authorized':True})
        self.rejected('collector/start', {})
        self.assertEqual(self.call('summary')['readings'], 0)

    def test_expired_uncertain_reading_does_not_keep_device_online_forever(self):
        self.call('devices', {'id':'uncertain-device','name':'Old uncertain sample'})
        self.call('sources', {'id':'uncertain-source','device_id':'uncertain-device','driver_id':'bacnet_ip',
                             'config':{'simulation':True},'enabled':False,'authorized':False,'interval_seconds':1})
        self.call('points', {'id':'uncertain-point','device_id':'uncertain-device','source_id':'uncertain-source',
                            'name':'Temperature','unit':'degC'})
        with Store(self.path) as store:
            store.insert_readings([{'device_id':'uncertain-device','point_id':'uncertain-point','source_id':'uncertain-source',
                'value':20,'quality':'uncertain','unit':'degC','observed_at':'2020-01-01T00:00:00Z','idempotency_key':'old-uncertain'}])
        latest = self.call('points/uncertain-point/latest')['reading']
        self.assertEqual(latest['quality'], 'stale')
        self.assertEqual(latest['stored_quality'], 'uncertain')
        equipment = next(n for n in self.call('topology')['nodes'] if n.get('device_id')=='uncertain-device')
        self.assertFalse(self.call('topology/nodes/'+equipment['id'])['states']['online'])
        self.assertEqual(self.call('points/uncertain-point/readings')['items'][0]['quality'], 'uncertain')

    def test_known_metadata_and_unavailable_honeywell_do_not_send_network_traffic(self):
        original = socket.create_connection
        def only_test_http(address, *args, **kwargs):
            self.assertEqual(address, ('127.0.0.1', self.server.server_port))
            return original(address, *args, **kwargs)
        with patch('socket.create_connection', side_effect=only_test_http):
            result = self.call('discovery/run', {'provider_id':'known_gateway','config':{
                'gateway_id':'BNA-ARCHIVE','address':'192.0.2.1','model':'Q7055A1015 / BNA-2CS',
                'protocol':'excel5000_c_bus','channels':[{'channel_id':'ch1'},{'channel_id':'ch2'}]}})
        self.assertFalse(result['raw_evidence']['industrial_traffic_sent'])
        self.assertTrue(all(n['identification_status']=='unknown' for n in result['records']))
        self.rejected('discovery/run', {'provider_id':'honeywell_c_bus'})
        self.rejected('discovery/run', {'provider_id':'simulation_honeywell','config':{'scan':True}})
        self.assertEqual(self.call('sources')['items'], [])

    def test_offline_engineering_schema_sample_import_and_api_v1_history(self):
        self.assertIn('properties', self.call('engineering/schema'))
        document = self.call('engineering/example?format=json')
        batch = self.call('discovery/run', {'provider_id':'offline_import','config':{'format':'json','content':json.dumps(document)}})
        self.assertEqual(self.call('summary')['readings'], 0)
        self.call('discovery/batches/'+batch['batch_id']+'/adopt', {'confirm_relationships':True})
        topology = self.call('topology')
        equipment = next(n for n in topology['nodes'] if n['kind']=='equipment')
        detail = self.call('topology/nodes/'+equipment['id'])
        self.assertFalse(detail['states']['online'])
        self.assertTrue(detail['states']['raw_data_available'])
        self.assertFalse(detail['states']['condition_valid'])
        self.assertEqual(detail['states']['mode'], 'offline')
        self.assertTrue(all(r['data_mode']=='offline' for r in detail['latest'].values() if r))
        self.assertEqual(self.call('summary')['readings'], 3)
        point = next(p for p in detail['points'] if self.call('points/'+p['id']+'/readings')['total'])
        self.assertGreater(self.call('points/'+point['id']+'/readings')['total'], 0)
        self.assertGreater(len(self.call('honeywell/templates')['items']), 0)

    def test_restart_retains_topology_mapping_history_observation_and_no_autocollect(self):
        adopted = self.adopt()
        self.collect()
        observation = self.call('observations', {'device_id':adopted['device_ids'][0], 'phenomenon':'现场待验证', 'status':'pending'})
        self.call('asset-links', {'device_id':adopted['device_ids'][0],'asset_id':'stable-original-asset'})
        before = self.call('topology')
        self.stop_server()
        self.start_server()
        after = self.call('topology')
        self.assertEqual(before['nodes'], after['nodes'])
        self.assertEqual(before['relationships'], after['relationships'])
        self.assertEqual(self.call('summary')['readings'], 35)
        self.assertEqual(self.call('observations')['items'][0]['id'], observation['id'])
        self.assertEqual(self.call('asset-links')['items'][0]['asset_id'], 'stable-original-asset')
        self.assertFalse(self.call('collector/status')['running'])


if __name__ == '__main__':
    unittest.main()
