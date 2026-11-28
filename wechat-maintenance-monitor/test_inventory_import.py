import copy
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import unit_map
from inventory_import import ingest_inventory, list_reviews, resolve_review
from inventory_summary import inventory_summary
from workbench import Invalid, Workbench


def mobile(name='手机盘点', code='', **kw):
    return {'id': str(uuid4()), 'revision': 1, 'name': name, 'code': code, 'location': '',
            'type': 'water', 'air': {'label': '', 'connection': 'mixed'},
            'cabinet': {'controller': 'unknown', 'layout': 'unknown'}, 'points': [], **kw}


def point(pid, **changes):
    template = {**unit_map._template('water', 'mixed'), **unit_map._template('dx', 'mixed')}[pid]
    return dict(template, status='uninspected', note='') | changes


class InventoryImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'workbench.sqlite3'
        self.store = Workbench(self.path)
        self.addCleanup(self.store.close)
        self.ecm = Mock(enabled=False)

    def ingest(self, *rows):
        return ingest_inventory(self.store, {'format': 'cn.maintenance.inventory', 'version': 1,
                                             'devices': list(rows)})

    def assets(self):
        return self.store.state()['state']['devices']

    def register(self, name, code):
        return self.store.upsert({'revision': self.store.state()['revision'], 'collection': 'devices',
                                  'record': {'name': name, 'code': code, 'status': '在用'}})['id']

    def test_repeat_older_conflicting_revision_and_invalid_batch(self):
        data = mobile(code='M-1', points=[point('fan', status='fault', note='卡滞')])
        self.assertEqual(self.ingest(data)['created'], 1)
        repeated = self.ingest(data)
        self.assertEqual((repeated['unchanged'], repeated['conflicts']), (1, []))
        second = copy.deepcopy(data)
        second['revision'] = 2
        second['points'][0]['note'] = '待修'
        self.assertEqual(self.ingest(second)['updated'], 1)
        self.assertEqual(self.ingest(data)['stale'], 1)
        self.assertTrue(self.ingest(dict(second, location='同版不同数据'))['conflicts'])
        self.assertEqual(self.assets()[0]['location'], '')
        key = 'local:' + self.assets()[0]['id']
        self.assertEqual(next(p['note'] for p in unit_map.points(self.store, self.ecm, key)['points']
                              if p['id'] == 'fan'), '待修')
        for bad in [dict(data, id='非UUID'), dict(data, revision=True),
                    dict(data, points=[dict(point('fan'), id=unit_map.OLD_VALVE_ID)]),
                    dict(data, points=[point('fan'), point('fan')]),
                    dict(data, points=[point('water-valve-body'), point('water-valve-actuator', zone='water-supply')])]:
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                self.ingest(mobile(code='NEW'), bad)
            self.assertEqual(len(self.assets()), 1)

    def test_match_code_preserve_desktop_three_way_and_omitted_points(self):
        self.register('同名称', '')
        local_id = self.register('原电脑名称', 'A-01')
        key = 'local:' + local_id
        unit_map.set_type(self.store, self.ecm, {'deviceId': key, 'type': 'water'})
        unit_map.save_point(self.store, self.ecm, dict(point('fan', status='normal', note='电脑原备注'),
                                                       type='water', deviceId=key))
        data = mobile('手机不同名称', code='A-01', location='二层',
                      points=[point('fan', status='fault', note='手机原备注'), point('water-valve-body', status='fault')])
        first = self.ingest(data)
        self.assertEqual((first['created'], first['updated']), (0, 1))
        self.assertTrue(first['conflicts'])
        device = next(d for d in self.assets() if d['id'] == local_id)
        self.assertEqual((device['name'], device['location']), ('原电脑名称', '二层'))
        unit_map.save_point(self.store, self.ecm, dict(point('fan', status='normal', note='电脑新备注'),
                                                       type='water', deviceId=key))
        self.store.upsert({'revision': self.store.state()['revision'], 'collection': 'devices', 'id': local_id,
                           'record': {'location': '电脑改三层'}})
        second = dict(data, revision=2, location='手机也改层', cabinet={'controller': 'ddc', 'layout': 'combined'},
                      points=[point('fan', status='fault', note='手机新备注')])
        result = self.ingest(second)
        self.assertTrue(result['conflicts'])
        self.assertEqual(next(d['location'] for d in self.assets() if d['id'] == local_id), '电脑改三层')
        view = unit_map.points(self.store, self.ecm, key)
        points = {p['id']: p for p in view['points']}
        self.assertEqual(points['fan']['note'], '电脑新备注')
        self.assertEqual(points['water-valve-body']['status'], 'fault')
        self.assertEqual(view['cabinet'], second['cabinet'])
        same_name = mobile('同名称', code='')
        self.assertEqual(self.ingest(same_name)['created'], 1)
        self.assertEqual(len(self.assets()), 3)

    def test_hidden_points_valve_position_and_deleted_device(self):
        data = mobile(type='dx', air={'label': '', 'connection': 'return'}, points=[
            point('outdoor-damper', status='fault'), point('water-valve-body', status='fault', zone='water-supply'),
            point('water-valve-actuator', status='normal', zone='water-supply'), point('fan', status='normal')])
        self.ingest(data)
        key = 'local:' + self.assets()[0]['id']
        self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['fault'], 0)
        water = unit_map.set_type(self.store, self.ecm, {'deviceId': key, 'type': 'water'})
        self.assertEqual([(p['zone'], p['status']) for p in water['points'] if p['id'] in unit_map.VALVE_PART_IDS],
                         [('water-supply', 'fault'), ('water-supply', 'normal')])
        unit_map.save_point(self.store, self.ecm, dict(point('water-valve-actuator', status='fault',
                                                              note='电脑已记'), type='water', deviceId=key))
        third = dict(data, revision=2, points=[point('water-valve-body', status='normal', zone='water-supply')])
        self.ingest(third)
        updated = {p['id']: p for p in unit_map.points(self.store, self.ecm, key)['points']}
        self.assertEqual(updated['water-valve-body']['zone'], 'water-return')
        self.assertEqual(updated['water-valve-actuator']['note'], '电脑已记')
        self.store.delete({'revision': self.store.state()['revision'], 'collection': 'devices', 'id': self.assets()[0]['id']})
        self.assertTrue(self.ingest(dict(third, revision=3))['conflicts'])
        self.assertEqual(self.assets(), [])

    def test_database_failure_rolls_back_all_devices_and_mappings(self):
        self.store.db.execute("""CREATE TRIGGER reject_inventory_fixture BEFORE INSERT ON unit_map_points
                                 WHEN NEW.note='故障注入' BEGIN SELECT RAISE(ABORT,'fixture failure'); END""")
        first = mobile(code='M-1')
        second = mobile(code='M-2', points=[point('fan', note='故障注入')])
        with self.assertRaises(sqlite3.IntegrityError):
            self.ingest(first, second)
        self.assertEqual(self.assets(), [])
        for table in ('inventory_mobile_devices', 'unit_map_types', 'unit_map_air', 'unit_map_points'):
            self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0)

    def test_mobile_custom_points_show_on_owned_diagram_and_merge_each_field(self):
        gauge = dict(id='extra-' + str(uuid4()), owner='water', name='现场水温表', zone='water-return',
                     kind='temperature', status='fault', note='初次记录')
        hidden = dict(gauge, id='extra-' + str(uuid4()), owner='dx', name='液管表', zone='liquid-line')
        data = mobile(code='A', points=[gauge, hidden])
        self.assertEqual(self.ingest(data)['created'], 1)
        key = 'local:' + self.assets()[0]['id']

        def displayed():
            return {p['id']: p for p in unit_map._view(self.store, key)['points']}

        self.assertEqual(displayed()[gauge['id']]['status'], 'fault')
        self.assertNotIn(hidden['id'], displayed())
        self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['fault'], 1)
        unit_map.save_point(self.store, self.ecm, dict(displayed()[gauge['id']], type='water', deviceId=key,
                                                       note='电脑校核', status='normal'))
        changed = dict(gauge, name='新增压差表', zone='water-supply', kind='pressure', note='手机更新')
        updated = dict(data, revision=2, points=[changed])
        result = self.ingest(updated)
        self.assertEqual((result['updated'], len(result['conflicts'])), (1, 1))
        self.assertIn('新增压差表', result['conflicts'][0])
        self.assertEqual(displayed()[gauge['id']], {k: v for k, v in dict(changed, note='电脑校核',
                                                                          status='normal').items() if k != 'owner'})
        self.assertEqual(self.ingest(updated)['unchanged'], 1)
        unit_map.save_point(self.store, self.ecm, dict(displayed()[gauge['id']], type='water', deviceId=key,
                                                       zone='body', kind='other'))
        third = dict(updated, revision=3, points=[dict(changed, zone='water-return', kind='temperature')])
        conflict = self.ingest(third)
        self.assertEqual((conflict['unchanged'], len(conflict['conflicts'])), (1, 3))
        self.assertEqual((displayed()[gauge['id']]['zone'], displayed()[gauge['id']]['kind']), ('body', 'other'))
        unit_map.set_type(self.store, self.ecm, {'deviceId': key, 'type': 'dx'})
        self.assertNotIn(gauge['id'], displayed())
        self.assertEqual(displayed()[hidden['id']]['name'], '液管表')
        self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['fault'], 1)

    def test_custom_point_identity_and_owner_validation_is_atomic(self):
        pid = 'extra-99999999-aaaa-4bbb-8ccc-111111111111'
        gauge = dict(id=pid, owner='water', name='水压表', zone='water-supply',
                     kind='pressure', status='normal', note='')
        data = mobile(code='A', points=[gauge])
        self.ingest(data)
        key = 'local:' + self.assets()[0]['id']
        for invalid in [dict(gauge, id='extra-bad'), dict(gauge, id=pid.upper()), dict(gauge, id=pid.replace('-', '')),
                        dict(gauge, owner='unknown'), dict(gauge, zone='gas-line'), dict(gauge, kind='gauge'),
                        {k: v for k, v in gauge.items() if k != 'owner'},
                        dict(gauge, owner='dx', zone='gas-line')]:
            with self.subTest(invalid=invalid), self.assertRaises(Invalid):
                self.ingest(mobile(code='NEW'), dict(data, revision=2, points=[invalid]))
            self.assertEqual(len(self.assets()), 1)
        self.assertEqual(self.ingest(dict(data, revision=2, points=[dict(gauge, note='已校核')]))['updated'], 1)
        self.assertEqual([p['note'] for p in unit_map._view(self.store, key)['points'] if p['id'] == pid], ['已校核'])

    def test_device_status_is_optional_for_older_exports_and_separate_from_point_status(self):
        local_id = self.register('原设备', 'A')
        self.store.upsert({'revision': self.store.state()['revision'], 'collection': 'devices', 'id': local_id,
                           'record': {'status': '停用'}})
        existing = mobile(name='原设备', code='A', status='在用', points=[point('fan', status='normal')])
        first = self.ingest(existing)
        self.assertTrue(any('设备状态' in problem for problem in first['conflicts']))
        self.assertEqual(self.assets()[0]['status'], '停用')
        older_format = {k: v for k, v in existing.items() if k != 'status'}
        self.ingest(dict(older_format, revision=2))
        self.assertEqual(self.assets()[0]['status'], '停用')
        self.ingest(mobile('旧包设备', code='B'),
                    mobile('手机报修', code='C', status='维修中', points=[point('fan', status='fault')]))
        states = {d['code']: d['status'] for d in self.assets()}
        self.assertEqual(states, {'A': '停用', 'B': '在用', 'C': '维修中'})
        listed = {d['code']: (d['status'], d['fault']) for d in inventory_summary(self.store, self.ecm)['devices']}
        self.assertEqual(listed, {'A': ('停用', 0), 'B': ('在用', 0), 'C': ('维修中', 1)})
        with self.assertRaises(Invalid):
            self.ingest(mobile(status='normal'))

    def test_concurrent_replays_and_independent_revisions_survive_reopen(self):
        first = mobile(code='ONE', revision=4)
        package = {'format': 'cn.maintenance.inventory', 'version': 1, 'devices': [first]}
        def import_on_new_connection():
            store = Workbench(self.path)
            try:
                return ingest_inventory(store, package)
            finally:
                store.close()
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(import_on_new_connection) for _ in range(2)]
            results = [job.result() for job in jobs]
        self.assertEqual(sum(r['created'] for r in results), 1)
        self.assertEqual(sum(r['unchanged'] for r in results), 1)
        other = mobile(code='TWO', revision=1)
        result = self.ingest(dict(first, revision=2, name='过期'), other)
        self.assertEqual((result['stale'], result['created']), (1, 1))
        self.assertEqual({d['code'] for d in self.assets()}, {'ONE', 'TWO'})

    def test_independent_baselines_and_persistent_conflict_resolution(self):
        local = self.register('AHU', 'A')
        def desktop(status):
            self.store.upsert({'revision': self.store.state()['revision'], 'collection':'devices',
                               'id':local,'record':{'status':status}})
        desktop('停用')
        data = mobile('AHU', 'A', status='在用')
        first = self.ingest(data)
        self.assertTrue(first['conflicts'])
        self.assertEqual(first['conflicts'], self.ingest(data)['conflicts'])
        stale_id = list_reviews(self.store)['reviews'][0]['id']
        desktop('在用')
        newer = dict(data, revision=2, status='维修中')
        self.assertTrue(self.ingest(newer)['conflicts'])
        self.assertEqual(self.assets()[0]['status'], '在用')
        with self.assertRaises(Invalid):
            resolve_review(self.store, {'id':stale_id, 'choice':'phone'})
        review, = list_reviews(self.store)['reviews']
        self.assertEqual(resolve_review(self.store, {'id': review['id'], 'choice':'phone'})['reviews'], [])
        self.assertEqual(self.assets()[0]['status'], '维修中')
        self.assertFalse(self.ingest(newer)['conflicts'])

    def test_valid_batch_code_chain_and_swap(self):
        a, b = mobile('一', 'A'), mobile('二','B')
        self.ingest(a,b)
        for rev, (ca,cb) in enumerate([('B','C'),('C','B')], start=2):
            result=self.ingest(dict(a,code=ca,revision=rev),dict(b,code=cb,revision=rev))
            self.assertEqual(result['conflicts'], [])
            self.assertEqual({d['name']:d['code'] for d in self.assets()}, {'一':ca, '二':cb})

    def test_custom_identity_requires_choice_before_counting(self):
        p = dict(id='extra-'+str(uuid4()), owner='water', zone='water-return', kind='pressure', name='回水表',
                 status='fault', note='')
        first = mobile('设备', 'A', points=[p])
        self.ingest(first)
        for is_same, expected in [(True,1),(False,2)]:
            other = dict(p, id='extra-'+str(uuid4()))
            second = mobile('设备', 'A', points=[other])
            self.assertTrue(self.ingest(second)['conflicts'])
            self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['fault'],1)
            rev, = list_reviews(self.store)['reviews']
            choice = 'same:'+p['id'] if is_same else 'different'
            resolve_review(self.store,{'id':rev['id'],'choice':choice})
            self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['fault'],expected)
            self.assertFalse(self.ingest(second)['conflicts'])
            self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['fault'],expected)

    def test_external_identity_resolves_without_duplicate_and_imports_offline(self):
        ext = {'id':'ecm:e', 'name':'ECM', 'code':'A', 'location':'层1','source':'ecm','ecmMode':'production'}
        phone=mobile('手机原称','A',status='维修中',points=[point('fan', status='fault')])
        result=ingest_inventory(self.store,{'format':'cn.maintenance.inventory','version':1,'devices':[phone]},[ext])
        self.assertTrue(result['conflicts'])
        self.assertEqual(self.assets(),[])
        review,=list_reviews(self.store)['reviews']
        resolve_review(self.store,{'id':review['id'],'choice':'ecm:e'})
        self.assertEqual(self.assets(),[])
        self.assertEqual(self.store.db.execute('SELECT status FROM inventory_ecm_status WHERE device_id=?',('ecm:e',)).fetchone()[0],'维修中')
        self.assertEqual(next(p['status'] for p in unit_map._view(self.store,'ecm:e')['points'] if p['id']=='fan'),'fault')
        self.assertEqual(self.ingest(dict(phone,revision=2,points=[point('fan',status='normal')]))['updated'],1)
        self.assertEqual(next(p['status'] for p in unit_map._view(self.store,'ecm:e')['points'] if p['id']=='fan'),'normal')

    def test_acknowledged_divergence_compares_each_side_to_its_own_baseline(self):
        local = self.register('机组','B')
        data = mobile('机组','B',status='停用')
        self.ingest(data)
        review, = list_reviews(self.store)['reviews']
        resolve_review(self.store,dict(id=review['id'],choice='desktop'))
        self.store.upsert(dict(revision=self.store.state()['revision'],collection='devices',id=local,record={'status':'停用'}))
        changed = dict(data,revision=2,status='维修中')
        self.assertTrue(self.ingest(changed)['conflicts'])
        self.assertEqual(self.assets()[0]['status'],'停用')
        review, = list_reviews(self.store)['reviews']
        resolve_review(self.store,dict(id=review['id'],choice='desktop'))
        # Only the phone changes since the acknowledgement.
        self.assertFalse(self.ingest(dict(changed,revision=3,status='在用'))['conflicts'])
        self.assertEqual(self.assets()[0]['status'],'在用')

    def test_unrelated_middle_import_does_not_acknowledge_new_desktop_fault(self):
        phone=mobile(code='F',points=[point('fan',status='normal')])
        self.ingest(phone)
        key='local:'+self.assets()[0]['id']
        unit_map.save_point(self.store,self.ecm,dict(point('fan',status='fault'),type='water',deviceId=key))
        phone=dict(phone,revision=2,location='二楼')
        self.assertFalse(self.ingest(phone)['conflicts'])
        phone=dict(phone,revision=3,points=[point('fan',status='uninspected')])
        self.assertTrue(self.ingest(phone)['conflicts'])
        self.assertEqual(next(p['status'] for p in unit_map._view(self.store,key)['points'] if p['id']=='fan'),'fault')

    def test_second_phone_observing_point_first_time_respects_desktop_reset(self):
        a=mobile('机组','K',points=[point('fan',status='fault',note='原故障')])
        b=mobile('机组','K')
        self.ingest(a,b)
        key='local:'+self.assets()[0]['id']
        unit_map.save_point(self.store,self.ecm,dict(point('fan',status='uninspected',note=''),type='water',deviceId=key))
        r=self.ingest(dict(b,revision=2,points=[point('fan',status='normal',note='手机旧读数')]))
        self.assertEqual(len(r['conflicts']),2)
        q=next(p for p in unit_map._view(self.store,key)['points'] if p['id']=='fan')
        self.assertEqual((q['status'],q['note']),('uninspected',''))

    def test_old_phone_only_baseline_is_conservative_even_on_equal_revision(self):
        data = mobile('机组','B',status='在用')
        self.ingest(data)
        revision,raw=self.store.db.execute('SELECT revision,baseline FROM inventory_mobile_devices').fetchone()
        self.store.db.execute('UPDATE inventory_mobile_devices SET baseline=?',(json.dumps(json.loads(raw)['phone']),))
        self.store.db.commit()
        self.store.upsert(dict(revision=self.store.state()['revision'],collection='devices',id=self.assets()[0]['id'],
                               record={'status':'停用'}))
        self.assertTrue(self.ingest(dict(data,revision=revision))['conflicts'])
        self.assertEqual(self.assets()[0]['status'],'停用')
        reopened=Workbench(self.path)
        try:
            review, = list_reviews(reopened)['reviews']
            resolve_review(reopened,dict(id=review['id'],choice='desktop'))
        finally:
            reopened.close()
        self.assertEqual(list_reviews(self.store)['reviews'],[])
        self.assertFalse(self.ingest(data)['conflicts'])

    def test_external_plus_local_requires_choice_and_distinct_does_not_reuse_local_code(self):
        local = self.register('本地','C')
        ext={'id':'ecm:external','name':'控制台','code':'C','location':'一层','ecmMode':'production'}
        def submit(p):
            return ingest_inventory(self.store,dict(format='cn.maintenance.inventory',version=1,devices=[p]),[ext])
        phone = mobile('独立机组','C')
        self.assertTrue(submit(phone)['conflicts'])
        review, = list_reviews(self.store)['reviews']
        self.assertEqual({o['value'] for o in review['options']},{'local:'+local,'ecm:external','different'})
        resolve_review(self.store,dict(id=review['id'],choice='different'))
        self.assertEqual({d['name']:d['code'] for d in self.assets()},{'本地':'C','独立机组':''})
        self.assertFalse(submit(phone)['conflicts'])
        self.assertFalse(submit(dict(phone,code='新编号',revision=2))['conflicts'])
        self.assertEqual({d['name']:d['code'] for d in self.assets()},{'本地':'C','独立机组':'新编号'})

    def test_external_review_rechecks_live_candidates_even_if_live_directory_is_empty(self):
        ext={'id':'ecm:e','code':'A','name':'外机','location':'层1','ecmMode':'production'}
        phone=mobile('移动登记','A')
        ingest_inventory(self.store,dict(format='cn.maintenance.inventory',version=1,devices=[phone]),[ext])
        stale,=list_reviews(self.store,[ext])['reviews']
        for online in [[],[dict(ext,code='B')],[dict(ext,ecmMode='simulation')]]:
            with self.subTest(online=online):
                current,=list_reviews(self.store,online)['reviews']
                self.assertEqual([o['value'] for o in current['options']],['different'])
                with self.assertRaises(Invalid):
                    resolve_review(self.store,dict(id=stale['id'],choice='ecm:e'),online)
        self.assertEqual(self.assets(),[])
        # With no live source, explicitly confirm against the last saved candidate.
        resolve_review(self.store,dict(id=stale['id'],choice='ecm:e'),None)
        self.assertEqual(self.store.db.execute('SELECT device_id FROM inventory_mobile_devices').fetchone()[0],'ecm:e')

    def test_similar_manual_desktop_point_receives_new_mobile_revisions(self):
        local = self.register('1','A')
        key='local:'+local
        unit_map.set_type(self.store,self.ecm,dict(deviceId=key,type='water'))
        original=unit_map.save_point(self.store,self.ecm,dict(deviceId=key,type='water',name='P1',kind='pressure',
                                     zone='water-return',note='电脑说明',status='normal'))
        p=dict(original,id='extra-'+str(uuid4()),owner='water',status='fault',note='手机说明')
        phone=mobile('1','A',points=[p])
        self.ingest(phone)
        review,=list_reviews(self.store)['reviews']
        options=resolve_review(self.store,{'id':review['id'],'choice':'same:'+original['id']})['reviews']
        self.assertEqual(len(options),2)
        for item in options:
            resolve_review(self.store,dict(id=item['id'],choice='phone'))
        self.assertEqual(self.ingest(dict(phone,revision=2,points=[dict(p,note='后续更新')]))['conflicts'],[])
        actual=[q for q in unit_map._view(self.store,key)['points'] if q['name']=='P1']
        self.assertEqual([(q['id'],q['status'],q['note']) for q in actual],[(original['id'],'fault','后续更新')])

    def test_point_matching_ignores_spacing_case_and_fullwidth_but_preserves_original_label(self):
        p=dict(id='extra-'+str(uuid4()),name='Ｐ１',kind='pressure',zone='water-return',
               owner='water',status='fault',note='')
        self.ingest(mobile('机组','C',points=[p]))
        self.ingest(mobile('机组','C',points=[dict(p,id='extra-'+str(uuid4()),name='p 1')]))
        item,=list_reviews(self.store)['reviews']
        self.assertEqual(item['kind'],'point')
        self.assertEqual(inventory_summary(self.store,self.ecm)['totals']['fault'],1)
        key='local:'+self.assets()[0]['id']
        self.assertTrue(any(q['name']=='Ｐ１' for q in unit_map._view(self.store,key)['points']))

    def test_historical_same_number_is_acknowledged_without_moving_device(self):
        data=mobile('旧机','L')
        self.ingest(data)
        key=self.assets()[0]['id']
        self.store.upsert(dict(revision=self.store.state()['revision'],collection='orders',
                               record=dict(deviceId=key,fault='原工单',status='待处理',type='报修',date='2026-11-27')))
        raw=self.store.db.execute('SELECT baseline FROM inventory_mobile_devices').fetchone()[0]
        self.store.db.execute('UPDATE inventory_mobile_devices SET baseline=?',(json.dumps(json.loads(raw)['phone']),))
        self.store.db.commit()
        self.ingest(data)  # Migrate while the external directory is not available.
        ext={'id':'ecm:s','code':'L','name':'外部同号','location':'','ecmMode':'production'}
        package=dict(format='cn.maintenance.inventory',version=1,devices=[data])
        self.assertTrue(ingest_inventory(self.store,package,[ext])['conflicts'])
        item,=list_reviews(self.store)['reviews']
        self.assertIn('保留原本地绑定',item['options'][0]['label'])
        resolve_review(self.store,dict(id=item['id'],choice='ack'))
        self.assertFalse(ingest_inventory(self.store,package,[ext])['conflicts'])
        self.assertEqual(self.store.state()['state']['orders'][0]['deviceId'],key)

    def test_existing_historical_duplicate_is_preserved_until_confirmed_and_archived(self):
        source='extra-'+str(uuid4())
        target='extra-'+str(uuid4())
        p=dict(id=source,name='P1',kind='pressure',zone='water-supply',owner='water',status='fault',note='原登记')
        phone=mobile('机组','L',points=[p])
        self.ingest(phone)
        key='local:'+self.assets()[0]['id']
        db=self.store.db
        db.execute('DELETE FROM inventory_point_links')
        db.execute("""INSERT INTO unit_map_points(device_id,point_id,unit_type,name,status,note,zone,kind)
                   VALUES(?,?,'water','P1','normal','另一本记录','water-supply','pressure')""",(key,target))
        raw=db.execute('SELECT baseline FROM inventory_mobile_devices').fetchone()[0]
        db.execute('UPDATE inventory_mobile_devices SET baseline=?',(json.dumps(json.loads(raw)['phone']),))
        db.commit()
        self.ingest(phone)
        item,=list_reviews(self.store)['reviews']
        self.assertEqual(sum(q['name']=='P1' for q in unit_map._view(self.store,key)['points']),2)
        resolve_review(self.store,dict(id=item['id'],choice='same:'+target))
        view=unit_map._view(self.store,key)
        self.assertEqual([q['id'] for q in view['points'] if q['name']=='P1'],[target])
        self.assertEqual([(q['status'],q['note']) for q in view['legacyPoints']], [('fault','原登记')])
        self.assertEqual(len(list_reviews(self.store)['reviews']),2)  # Compare both notes and observations.


if __name__ == '__main__':
    unittest.main()
