import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ecm_adapter import ECMUnavailable
from server import Server
from workbench import Workbench


class Directory:
    enabled = True

    def __init__(self, devices):
        self.devices = devices
        self.online = True

    def get(self, path):
        if path != '/devices':
            raise AssertionError(f'Unexpected ECM route {path}')
        if not self.online:
            raise ECMUnavailable('ECM 离线')
        return {'items': self.devices}


class UnitMapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'records.sqlite3'
        store = Workbench(self.path)
        created = store.upsert({'revision': 0, 'collection': 'devices',
                                'record': {'name': '机组 A', 'code': 'A', 'status': '在用'}})
        self.asset = created['id']
        self.first = 'local:' + self.asset
        created = store.upsert({'revision': 1, 'collection': 'devices',
                                'record': {'name': '机组 B', 'code': 'B', 'status': '在用'}})
        self.second = 'local:' + created['id']
        # Reproduce the previous on-disk schema with its existing asset rows.
        store.db.executescript('DROP TABLE IF EXISTS unit_map_points; DROP TABLE IF EXISTS unit_map_ecm_devices; '
                               'DROP TABLE IF EXISTS unit_map_cabinets;')
        store.close()
        self.directory = Directory([{'id': self.asset, 'code': 'E', 'name': 'ECM 机组'}])
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.server = Server(('127.0.0.1', 0), self.path)
        self.server.ecm = self.directory
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def request(self, path, body=None):
        headers = {'Content-Type': 'application/json', 'X-Workbench-Token': self.server.token}
        payload = json.dumps(body).encode() if body is not None else None
        url = f'http://127.0.0.1:{self.server.server_port}' + path
        with urlopen(Request(url, data=payload, headers=headers), timeout=10) as response:
            return json.load(response)

    def diagram(self, device):
        return self.request('/api/unit-map?' + urlencode({'deviceId': device}))

    def points(self, device):
        return self.diagram(device)['points']

    def choose(self, device, unit_type):
        return self.request('/api/unit-map/type', {'deviceId': device, 'type': unit_type})

    def configure_air(self, device, label, connection):
        return self.request('/api/unit-map/air', {'deviceId': device, 'label': label, 'connection': connection})

    def save(self, device, point, unit_type='water'):
        body = dict(point, deviceId=device)
        if unit_type is not None:
            body['type'] = unit_type
        return self.request('/api/unit-map/point', body)

    def test_open_editor_preserves_concurrent_fault_and_requires_review_for_same_field(self):
        view = self.choose(self.first, 'water')
        fan = next(p for p in view['points'] if p['id'] == 'fan')
        opened = self.save(self.first, dict(fan, status='normal'))
        remote = self.save(self.first, dict(opened, status='fault'))
        merged = self.save(self.first, dict(opened, openedPoint=opened, note='电脑补记'))
        self.assertEqual((merged['point']['status'], merged['point']['note']), ('fault', '电脑补记'))
        with self.assertRaises(HTTPError) as error:
            self.save(self.first, dict(remote, openedPoint=remote, note='另一个备注'))
        self.assertEqual(error.exception.code, 409)
        conflict = json.load(error.exception)
        self.assertEqual(conflict['fields'], ['note'])
        self.assertEqual(conflict['currentPoint'], merged['point'])
        final = self.save(self.first, dict(merged['point'], openedPoint=conflict['currentPoint'], note='核对后的备注'))
        self.assertEqual(final['point']['status'], 'fault')

    def test_configuration_forms_do_not_undo_another_edit(self):
        original = self.configure_air(self.first, '新风', 'outdoor')['air']
        self.configure_air(self.first, '新风', 'mixed')
        merged = self.request('/api/unit-map/air', dict(original, opened=original, deviceId=self.first, label='混风机组'))
        self.assertEqual(merged['air'], {'connection':'mixed', 'label':'混风机组'})
        with self.assertRaises(HTTPError) as error:
            self.request('/api/unit-map/air', dict(original, opened=original, deviceId=self.first, connection='return'))
        self.assertEqual(error.exception.code, 409)

    def test_review_ecm_binding_reopen_and_offline_status_through_http(self):
        from uuid import uuid4
        payload = {'format':'cn.maintenance.inventory','version':1,'devices': [{
            'id':str(uuid4()), 'revision':1, 'code':'E', 'location':'东区', 'name':'手机记录',
            'status':'维修中', 'type':'water', 'air':{'label':'循环','connection':'mixed'},
            'cabinet':{'controller':'ddc','layout':'separate'},
            'points':[{'id':'fan','name':'送风机','kind':'component','zone':'body','status':'fault','note':'异响'}]
        }]}
        first = self.request('/api/inventory/import',payload)
        self.assertEqual(first['created'], 0)
        item, = self.request('/api/inventory')['reviews']
        self.assertEqual(item['kind'],'device')
        key = 'ecm:' + self.asset
        self.assertIn(key,[option['value'] for option in item['options']])
        self.directory.devices[0]['metadata'] = {'mode':'simulation'}
        with self.assertRaises(HTTPError) as error:
            self.request('/api/inventory/review',{'id':item['id'],'choice':key})
        self.assertEqual(error.exception.code,409)
        fresh, = self.request('/api/inventory')['reviews']
        self.assertNotIn(key,[option['value'] for option in fresh['options']])
        self.directory.devices[0]['metadata'] = {'mode':'production'}
        item, = self.request('/api/inventory')['reviews']
        self.request('/api/inventory/review',{'id':item['id'],'choice':key})
        self.directory.online = False
        result = self.request('/api/inventory')
        self.assertFalse(result['reviews'])
        self.assertEqual(result['totals']['devices'],3)
        row = next(d for d in result['devices'] if d['id']==key)
        self.assertEqual((row['status'], row['fault'], row['offline']), ('维修中',1,True))
        self.assertEqual(self.request('/api/inventory/import',payload)['unchanged'],1)

    def test_circuit_page_serves_schematic_without_private_files(self):
        origin = f'http://127.0.0.1:{self.server.server_port}'
        with urlopen(f'{origin}/jk35-circuit.html') as response:
            self.assertIn(b'circuitDiagram', response.read())
        with self.assertRaises(HTTPError) as unlisted:
            urlopen(f'{origin}/private.jpg')
        self.assertEqual(unlisted.exception.code, 404)

    def test_updates_are_scoped_to_unit_persist_and_back_up(self):
        listed = self.request('/api/unit-map/devices')
        self.assertEqual(listed['token'], self.server.token)
        self.assertEqual(listed['pointEditVersion'], 2)
        external = 'ecm:' + self.asset
        self.assertEqual({d['id'] for d in listed['devices']}, {self.first, self.second, external})
        self.assertTrue(all(d['type'] is None for d in listed['devices']))
        self.assertEqual(self.diagram(self.first), {'type': None, 'points': [], 'legacyPoints': [], 'savedAirPoints': [],
                                                   'cabinet': {'controller': 'unknown', 'layout': 'unknown'},
                                                   'air': {'label': '', 'connection': 'unknown'}})
        defaults = self.choose(self.first, 'water')['points']
        self.assertEqual([p['id'] for p in defaults], [
            'intake', 'filter', 'fan', 'outlet', 'water-coil',
            'supply-pressure', 'supply-temperature', 'return-pressure', 'return-temperature',
            'water-valve-body', 'water-valve-actuator'
        ])
        self.assertTrue(all(p['status'] == 'uninspected' and p['note'] == '' for p in defaults))
        inlet = dict(defaults[5], status='fault', note='指针卡滞', name='进水压力表 P-1')
        outlet = dict(defaults[8], status='fault', note='表盘破损')
        custom = {'name': '备用压力表', 'zone': 'water-return', 'kind': 'pressure', 'status': 'normal', 'note': ''}
        with ThreadPoolExecutor(3) as pool:
            saved_inlet, saved_outlet, created = pool.map(lambda p: self.save(self.first, p), [inlet, outlet, custom])
        self.assertEqual(saved_inlet, inlet)
        self.assertEqual(saved_outlet, outlet)
        self.assertTrue(created['id'])
        custom = self.save(self.first, dict(created, zone='water-supply', status='uninspected'))
        self.assertEqual(self.choose(self.second, 'water')['points'], defaults)
        self.assertEqual(self.choose(external, 'water')['points'], defaults)
        self.save(external, dict(defaults[6], status='normal'))
        self.directory.online = False
        self.assertTrue(self.request('/api/unit-map/devices')['ecmUnavailable'])
        self.assertIn(external, [d['id'] for d in self.request('/api/unit-map/devices')['devices']])
        self.assertEqual(self.points(external)[6]['status'], 'normal')
        points = self.points(self.first)
        self.assertEqual([p for p in points if p['status'] == 'fault'], [inlet, outlet])
        self.assertEqual(points[-1], custom)
        backup = Path(self.temp.name) / 'backup.sqlite3'
        with urlopen(f'http://127.0.0.1:{self.server.server_port}/api/backup') as response:
            backup.write_bytes(response.read())
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM unit_map_points').fetchone()[0], 4)
        self.stop()
        self.start()
        self.assertEqual(self.points(self.first), points)
        self.assertEqual(self.points(external)[6]['status'], 'normal')

    def test_rejects_invalid_point_or_unknown_device(self):
        inlet = self.choose(self.first, 'water')['points'][5]
        for changes in [{'zone': 'water-return'}, {'kind': 'temperature'}, {'status': 'broken'},
                        {'name': ' '}, {'id': 'missing'}, {'note': 'a' * 1001}]:
            with self.subTest(changes=changes), self.assertRaises(HTTPError) as caught:
                self.save(self.first, dict(inlet, **changes))
            self.assertEqual(caught.exception.code, 400)
        for device in ('demo', 'local:missing', 'ecm:missing'):
            with self.subTest(device=device), self.assertRaises(HTTPError) as caught:
                self.save(device, inlet)
            self.assertEqual(caught.exception.code, 400)
        custom = self.save(self.first, {k: v for k, v in inlet.items() if k != 'id'})
        with self.assertRaises(HTTPError):
            self.save(self.second, custom)
        self.request('/api/delete', {'revision': 2, 'collection': 'devices', 'id': self.asset})
        with self.assertRaises(HTTPError):
            self.points(self.first)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM unit_map_points').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM unit_map_types').fetchone()[0], 0)

    def test_old_whole_valve_is_history_and_split_parts_inherit_only_its_pipe_location(self):
        old = {'id': 'water-control-valve', 'name': '老整阀', 'zone': 'water-supply', 'kind': 'component',
               'status': 'fault', 'note': '历史整阀故障，原因未拆分'}
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO unit_map_types(device_id,unit_type) VALUES(?,'water')", (self.first,))
            db.executemany("""
                INSERT INTO unit_map_points(device_id,point_id,name,zone,kind,status,note,unit_type)
                VALUES(?,?,?,?,?,?,?,'water')
            """, [(self.first, 'supply-pressure', '供水侧压力表', 'water-supply', 'pressure', 'fault', '指针卡死'),
                  (self.first, 'custom-old-valve', '冷冻水电动调节阀', 'water-return', 'other', 'normal', '原手工登记'),
                  (self.first, old['id'], old['name'], old['zone'], old['kind'], old['status'], old['note'])])
            db.commit()
        upgraded = self.diagram(self.first)
        original = {p['id']: p for p in upgraded['points']}
        self.assertEqual(upgraded['legacyPoints'], [old])
        self.assertNotIn(old['id'], original)
        valve, actuator = original['water-valve-body'], original['water-valve-actuator']
        self.assertEqual((valve['name'], actuator['name']), ('调节阀阀体', '电动执行器'))
        for part in (valve, actuator):
            self.assertEqual((part['zone'], part['kind'], part['status'], part['note']),
                             ('water-supply', 'component', 'uninspected', ''))
        self.assertEqual(original['supply-pressure']['note'], '指针卡死')
        self.assertEqual(original['custom-old-valve']['note'], '原手工登记')
        marked = self.save(self.first, dict(valve, zone='water-return', status='fault', note='阀体渗漏'))
        for invalid in [{'zone': 'body'}, {'zone': 'air-in'}, {'zone': 'liquid-line'}, {'kind': 'pressure'},
                        {'openedValveZone': 'air-out'}]:
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError) as caught:
                self.save(self.first, dict(marked, **invalid))
            self.assertEqual(caught.exception.code, 400)
        self.assertNotIn(valve['id'], [p['id'] for p in self.configure_air(self.second, '', 'mixed')['points']])
        second = self.choose(self.second, 'water')
        self.assertEqual(next(p for p in second['points'] if p['id'] == valve['id']), dict(valve, zone='water-return'))
        self.assertEqual(second['legacyPoints'], [])
        # Version 5 clients can still record the whole valve without changing either split annotation.
        revised_old = self.save(self.first, dict(old, name='旧标签', note='旧版追加'))
        self.assertEqual(revised_old, dict(old, name='旧标签', note='旧版追加'))
        self.assertEqual(self.diagram(self.first)['legacyPoints'], [revised_old])
        dx = self.choose(self.first, 'dx')
        self.assertFalse({valve['id'], actuator['id'], old['id']} & {p['id'] for p in dx['points']})
        self.assertNotIn(revised_old, dx['legacyPoints'])
        with self.assertRaises(HTTPError):
            self.save(self.first, dict(marked, zone='body'), 'dx')
        self.stop()
        self.start()
        after_restart = self.choose(self.first, 'water')
        restored = {p['id']: p for p in after_restart['points']}
        self.assertEqual(restored, original | {valve['id']: marked, actuator['id']: dict(actuator, zone='water-return')})
        self.assertEqual(after_restart['legacyPoints'], [revised_old])

    def test_concurrent_valve_part_notes_preserve_shared_position_and_both_faults(self):
        initial = {p['id']: p for p in self.choose(self.first, 'water')['points']}
        valve = dict(initial['water-valve-body'], name='阀体 V1', status='fault', note='阀杆卡滞',
                     openedValveZone='water-return', zone='water-supply')
        actuator = dict(initial['water-valve-actuator'], name='执行器 M1', status='fault', note='电机异响',
                        openedValveZone='water-return')
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda p: self.save(self.first, p), [valve, actuator]))
        # Another tab opened the old return-side diagram. Changing only a note must preserve the newer pipe.
        stale = self.save(self.first, dict(actuator, note='电机异响，待修'))
        self.assertEqual(stale['zone'], 'water-supply')
        self.assertNotIn('openedValveZone', stale)
        points = {p['id']: p for p in self.points(self.first)}
        self.assertEqual(points[actuator['id']], stale)
        self.assertEqual(points[valve['id']], {k: v for k, v in valve.items() if k != 'openedValveZone'})
        self.save(self.first, dict(stale, zone='water-return', openedValveZone='water-supply'))
        moved = {p['id']: p for p in self.points(self.first)}
        for key in (valve['id'], actuator['id']):
            self.assertEqual(moved[key], dict(points[key], zone='water-return'))

    def test_two_types_share_only_four_fixed_air_components_and_roundtrip(self):
        water = self.choose(self.first, 'water')
        self.assertEqual(water, self.diagram(self.first))
        common_fan = dict(water['points'][2], status='fault', note='轴承异响')
        supply = dict(water['points'][5], status='fault', note='供水侧表针卡滞')
        self.save(self.first, common_fan)
        self.save(self.first, supply)
        custom = self.save(self.first, {'name': '机内测温点', 'zone': 'body', 'kind': 'temperature',
                                        'status': 'normal', 'note': '水机组新增'})
        dx = self.choose(self.first, 'dx')
        self.assertEqual(dx['type'], 'dx')
        self.assertEqual([p['id'] for p in dx['points']], [
            'intake', 'filter', 'fan', 'outlet', 'dx-coil', 'liquid-line', 'gas-line'
        ])
        self.assertEqual(dx['points'][2], common_fan)
        self.assertTrue(all(p['kind'] == 'component' for p in dx['points']))
        self.assertEqual(self.diagram(self.second)['type'], None)
        self.assertEqual(self.diagram('ecm:' + self.asset)['type'], None)
        self.assertEqual(next(d['type'] for d in self.request('/api/unit-map/devices')['devices']
                              if d['id'] == self.first), 'dx')
        with self.assertRaises(HTTPError) as stale:
            self.save(self.first, dict(common_fan, status='normal'), 'water')
        self.assertEqual(stale.exception.code, 409)
        with self.assertRaises(HTTPError):
            self.save(self.first, custom, 'dx')
        with self.assertRaises(HTTPError):
            self.save(self.first, dict(supply, zone='liquid-line'), 'dx')
        dx_custom = self.save(self.first, {'name': '机内测温点', 'zone': 'body', 'kind': 'temperature',
                                           'status': 'fault', 'note': '氟冷机组新增'}, 'dx')
        self.assertNotEqual(dx_custom['id'], custom['id'])
        dx_gas = self.save(self.first, dict(dx['points'][6], status='fault', note='气管保温破损'), 'dx')
        self.stop()
        self.start()
        self.assertEqual(self.diagram(self.first)['type'], 'dx')
        restored = self.choose(self.first, 'water')['points']
        self.assertEqual(restored[2], common_fan)
        self.assertEqual(restored[5], supply)
        self.assertEqual(restored[-1], custom)
        self.assertNotIn(dx_custom, restored)
        dx_again = self.choose(self.first, 'dx')
        self.assertEqual(dx_again['points'][6], dx_gas)
        self.assertEqual(dx_again['points'][-1], dx_custom)
        for invalid in (None, 'legacy', 'water-cooled', 0):
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError) as rejected:
                self.choose(self.first, invalid)
            self.assertEqual(rejected.exception.code, 400)
        self.assertEqual(self.diagram(self.first), dx_again)

    def test_upgrade_retains_original_water_annotations_and_untyped_clients(self):
        self.stop()
        old_rows = [
            ('fan', '送风机 F1', 'body', 'component', 'fault', '轴承异响'),
            ('in-pressure', '旧进水压力表', 'water-in', 'pressure', 'fault', '表盘松动'),
            ('condenser', '旧冷凝器', 'body', 'component', 'normal', '待核对归属'),
            ('legacy-custom', '新增探头', 'air-in', 'temperature', 'fault', '原表上标注'),
        ]
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                DROP TABLE unit_map_air;
                DROP TABLE unit_map_types;
                DROP TABLE unit_map_points;
                CREATE TABLE unit_map_points(
                    device_id TEXT NOT NULL, point_id TEXT NOT NULL, name TEXT NOT NULL,
                    zone TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL,
                    PRIMARY KEY(device_id,point_id)
                );
            """)
            db.executemany('INSERT INTO unit_map_points VALUES(?,?,?,?,?,?,?)',
                           [(self.first, *row) for row in old_rows])
            db.commit()
        self.start()
        old = self.diagram(self.first)
        self.assertEqual(old['air'], {'label': '', 'connection': 'unknown'})
        self.assertIsNone(old['type'])
        self.assertEqual(old['points'], [])
        fields = ('id', 'name', 'zone', 'kind', 'status', 'note')
        self.assertEqual(old['legacyPoints'], [dict(zip(fields, row)) for row in old_rows[1:]])
        # Old clients may continue editing genuine original-schema points.
        old_point = self.save(self.first, dict(old['legacyPoints'][0], note='旧接口补充'), None)
        self.assertIsNone(self.diagram(self.first)['type'])
        for unit_type in ('water', 'dx'):
            result = self.choose(self.first, unit_type)
            self.assertEqual(result['points'][2], dict(zip(fields, old_rows[0])))
            self.assertEqual(result['legacyPoints'][0], old_point)
            self.assertTrue(all(p['status'] == 'uninspected' for p in result['points'][4:]))
            self.assertFalse({p['id'] for p in result['points']} & {p['id'] for p in result['legacyPoints']})
        custom = self.save(self.first, {'name': '老界面追加', 'kind': 'other', 'zone': 'body',
                                        'status': 'normal', 'note': ''}, None)
        self.assertEqual(self.diagram(self.first)['legacyPoints'][-1], custom)
        with self.assertRaises(HTTPError):
            self.save(self.first, self.diagram(self.first)['points'][4], None)

    def test_air_configuration_and_dampers_are_independent_of_cooling(self):
        self.assertEqual(self.request('/api/health')['unitMapVersion'], 10)
        external = 'ecm:' + self.asset
        label = '二楼 回风/补风箱'
        named = self.configure_air(self.first, label, 'unknown')
        self.assertIsNone(named['type'])
        self.assertEqual(named['points'], [])
        self.assertEqual(named['air'], {'label': label, 'connection': 'unknown'})
        mixed = self.configure_air(self.first, label, 'mixed')
        by_id = {p['id']: p for p in mixed['points']}
        self.assertEqual(set(by_id), {'intake', 'filter', 'fan', 'outlet', 'outdoor-damper', 'return-damper'})
        def mark_unknown(point):
            return self.request('/api/unit-map/point', dict(point, deviceId=self.first, type=None))
        outdoor = mark_unknown(dict(by_id['outdoor-damper'], status='fault', note='室外风阀电机不转'))
        return_air = mark_unknown(dict(by_id['return-damper'], status='normal', note='现场已检'))
        intake = mark_unknown(dict(by_id['intake'], status='fault', note='入口检修标记'))
        for invalid in ({'name': '自建点', 'zone': 'body', 'kind': 'other', 'note': '', 'status': 'normal'},
                        dict(by_id['fan'], id='water-coil')):
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError):
                mark_unknown(invalid)
        # An original untyped intake edit cannot change either damper or the field label.
        self.save(self.first, dict(intake, note='旧进风口'), None)
        water = self.choose(self.first, 'water')
        self.assertEqual(water['air'], mixed['air'])
        self.assertIn(outdoor, water['points'])
        self.assertIn(return_air, water['points'])
        dx = self.choose(self.first, 'dx')
        self.assertIn(outdoor, dx['points'])
        with self.assertRaises(HTTPError):
            mark_unknown(outdoor)
        single = self.configure_air(self.first, '用户自由命名', 'return')
        self.assertEqual(single['type'], 'dx')
        self.assertIn(return_air, single['points'])
        self.assertNotIn(outdoor, single['points'])
        self.assertNotIn(outdoor, single['legacyPoints'])
        with self.assertRaises(HTTPError) as stale:
            self.save(self.first, outdoor, 'dx')
        self.assertEqual(stale.exception.code, 409)
        with self.assertRaises(HTTPError):
            self.save(self.first, outdoor, None)
        only_outdoor = self.configure_air(self.first, '', 'outdoor')
        self.assertIn(outdoor, only_outdoor['points'])
        self.assertNotIn(return_air, only_outdoor['points'])
        self.assertEqual(self.configure_air(self.first, '', 'unknown')['legacyPoints'], [])
        default_air = {'label': '', 'connection': 'unknown'}
        self.assertEqual(self.diagram(self.second)['air'], default_air)
        self.assertEqual(self.diagram(external)['air'], default_air)
        restored = self.configure_air(self.first, label, 'mixed')
        self.assertEqual(len(restored['points']), 9)
        self.assertIn(outdoor, restored['points'])
        self.assertIn(return_air, restored['points'])
        for bad_label, bad_connection in [(label, 'unknown-ish'), (label * 81, 'outdoor'), (1, 'return')]:
            with self.subTest(bad_connection=bad_connection), self.assertRaises(HTTPError):
                self.configure_air(self.first, bad_label, bad_connection)
        self.assertEqual(self.diagram(self.first), restored)
        self.assertEqual(self.configure_air(external, '独立 ECM 风机箱', 'return')['type'], None)
        self.directory.online = False
        listed = {d['id']: d for d in self.request('/api/unit-map/devices')['devices']}
        self.assertEqual(listed[self.first]['air'], restored['air'])
        self.assertEqual(listed[external]['air']['connection'], 'return')
        self.assertEqual(listed[self.second]['air'], default_air)
        backup = Path(self.temp.name) / 'air-backup.sqlite3'
        with urlopen(f'http://127.0.0.1:{self.server.server_port}/api/backup') as response:
            backup.write_bytes(response.read())
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('SELECT label,connection FROM unit_map_air WHERE device_id=?',
                                        (self.first,)).fetchone(), (label, 'mixed'))
        self.stop()
        self.start()
        self.assertEqual(self.diagram(self.first), restored)

    def test_combined_save_exposes_saved_air_points_and_is_atomic(self):
        self.choose(self.second, 'water')
        initial = self.diagram(self.first)
        self.assertIsNone(initial['type'])
        self.assertEqual(initial['points'], [])
        self.assertEqual(initial['savedAirPoints'], [])
        outdoor = {'id': 'outdoor-damper', 'name': '新风入口电动阀', 'zone': 'air-in', 'kind': 'component',
                   'status': 'fault', 'note': '执行器无反馈'}
        desired = {'label': '一层箱体', 'connection': 'outdoor'}
        request = dict(outdoor, deviceId=self.first, type=None, air=desired)
        invalids = [
            dict(request, air=None), dict(request, air={'label': '', 'connection': 'invalid'}),
            dict(request, air={'label': '名' * 81, 'connection': 'outdoor'}), dict(request, id='return-damper'),
            dict(request, id='nonexistent'), dict(request, type='dx'), dict(request, zone='body'),
            dict(request, deviceId='local:unknown'), {k: v for k, v in request.items() if k != 'type'},
        ]
        for invalid in invalids:
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError):
                self.request('/api/unit-map/point', invalid)
            self.assertEqual(self.diagram(self.first), initial)
        # Force the second disk write to fail after the valid air update.
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER fail_unit_point BEFORE INSERT ON unit_map_points
                          BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
        with self.assertRaises(HTTPError):
            self.request('/api/unit-map/point', request)
        self.assertEqual(self.diagram(self.first), initial)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('DROP TRIGGER fail_unit_point')
        saved = self.request('/api/unit-map/point', request)
        self.assertEqual(saved['point'], outdoor)
        self.assertEqual(saved['view'], self.diagram(self.first))
        self.assertEqual(saved['view']['savedAirPoints'], [outdoor])
        self.assertIsNone(saved['view']['type'])
        self.assertEqual(saved['view']['air'], desired)
        self.assertIn(outdoor, saved['view']['points'])
        self.assertEqual(self.request('/api/unit-map/point', request), saved)

        with self.assertRaises(HTTPError):
            self.request('/api/unit-map/point', dict(request, air=dict(desired, connection='mixed')))
        self.assertEqual(self.diagram(self.first), saved['view'])
        fan = next(p for p in saved['view']['points'] if p['id'] == 'fan')
        updated_fan = dict(fan, status='normal', note='送风机已验')
        self.assertEqual(self.request('/api/unit-map/point', dict(updated_fan, deviceId=self.first, type=None)),
                         updated_fan)
        hidden = self.configure_air(self.first, '接管待复核', 'unknown')
        self.assertEqual(hidden['points'], [])
        self.assertEqual(hidden['savedAirPoints'], [outdoor, updated_fan])
        return_only = self.configure_air(self.first, '', 'return')
        self.assertIn(outdoor, return_only['savedAirPoints'])
        self.assertNotIn(outdoor, return_only['points'])
        self.assertNotIn(outdoor, return_only['legacyPoints'])
        typed = self.choose(self.first, 'water')
        self.assertEqual(typed['savedAirPoints'], hidden['savedAirPoints'])
        cooling_point = typed['points'][-1]
        with self.assertRaises(HTTPError):
            self.request('/api/unit-map/point', dict(cooling_point, deviceId=self.first, type='water', air=desired))
        self.assertEqual(self.diagram(self.first), typed)
        self.assertEqual(self.diagram(self.second)['savedAirPoints'], [])

    def test_cabinet_configuration_is_per_device_independent_and_restored_from_backup(self):
        route = '/api/unit-map/cabinet'
        external = 'ecm:' + self.asset
        unknown = {'controller': 'unknown', 'layout': 'unknown'}
        device = self.choose(self.first, 'water')
        self.save(self.first, dict(device['points'][2], status='fault', note='送风机待修'))
        initial = self.diagram(self.first)
        self.assertEqual(initial['cabinet'], unknown)
        for controller in ('plc', 'ddc', 'unknown'):
            for layout in ('separate', 'combined', 'unknown'):
                config = {'controller': controller, 'layout': layout}
                result = self.request(route, dict(config, deviceId=self.first))
                self.assertEqual(result, dict(initial, cabinet=config))
        configured = {'controller': 'ddc', 'layout': 'separate'}
        expected = self.request(route, dict(configured, deviceId=self.first))
        for invalid in [{'controller': None, 'layout': 'combined'}, {'controller': 'plc', 'layout': 'other'},
                        {'controller': 'plc'}, {'layout': 'unknown'}]:
            with self.subTest(invalid=invalid), self.assertRaises(HTTPError) as rejected:
                self.request(route, dict(invalid, deviceId=self.first))
            self.assertEqual(rejected.exception.code, 400)
        with self.assertRaises(HTTPError):
            self.request(route, dict(configured, deviceId='local:missing'))
        self.assertEqual(self.diagram(self.first), expected)
        self.assertEqual(self.diagram(self.second)['cabinet'], unknown)
        self.assertEqual(self.diagram(external)['cabinet'], unknown)
        ecm_config = {'controller': 'plc', 'layout': 'unknown'}
        result = self.request(route, dict(ecm_config, deviceId=external))
        self.assertEqual(result['cabinet'], ecm_config)
        self.assertIsNone(result['type'])
        self.directory.online = False
        backup = Path(self.temp.name) / 'cabinet-restored.sqlite3'
        with urlopen(f'http://127.0.0.1:{self.server.server_port}/api/backup') as response:
            backup.write_bytes(response.read())
        self.stop()
        self.path = backup
        self.start()
        self.assertEqual(self.diagram(external)['cabinet'], ecm_config)
        self.assertEqual(self.diagram(self.first), expected)
        self.request('/api/delete', {'revision': 2, 'collection': 'devices', 'id': self.asset})
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('SELECT device_id FROM unit_map_cabinets').fetchall(), [(external,)])


if __name__ == '__main__':
    unittest.main()
