"""Self-authored fixtures only; no hospital names, addresses or source binaries."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote

from ecm.honeywell.dsp import parse_dsp
from ecm.honeywell.engineering import Engineering, parse_catalog
from ecm.honeywell.qdb import normalize_selection
from ecm.honeywell.evidence import inventory
from ecm.server import Server
from ecm.storage import Store

ROOT=Path(__file__).resolve().parents[1]


def framed(value):
    data=value.encode('gbk')+b'\0'
    return struct.pack('<I',len(data))+data


def document():
    data=bytes.fromhex('db34000000009311')+framed('SELF_TEMP')+framed('PV')+framed('display1')+framed('室内温度')
    d=parse_dsp(data,'fixture/301-CANDIDATE.dsp')
    proof=[{'file':'fixture/engineering.qdb','sha256':'a'*64,'method':'SELF_AUTHORED_FIXTURE','table':'tbl00000','record_key':{'ParentID':5}}]
    return {'schema_version':1,'source_key':'self-authored-h2','source_version':'fixture-1','displays':[d],
            'definitions':[{'native_id':'5','name':'SELF_TEMP','item_type':'Analog Input','user_address':'SELF_TEMP','controller_ref':'SELF_CONFIG','evidence':proof}],
            'controllers':[{'native_id':'2','name':'SELF_CONFIG','cbus_number':1,'point_server_alias':'SELF_TEST','configuration_id':'2','evidence':proof}]}


def parse(doc=None):return parse_catalog({'content':json.dumps(doc or document())})


class DSPTests(unittest.TestCase):
    def test_binding_has_exact_byte_evidence_not_guessed_type_or_unit(self):
        d=document()['displays'][0]; b=d['bindings'][0]
        self.assertEqual(b['logical_name'],'SELF_TEMP'); self.assertEqual(b['property'],'PV')
        self.assertEqual(b['object_hint'],'display1'); self.assertEqual(b['evidence'][0]['byte_offset'],12)
        self.assertEqual(bytes.fromhex(b['evidence'][0]['raw_hex']),b'SELF_TEMP')
        self.assertEqual(b['evidence_level'],'POINT_REFERENCE_FOUND');self.assertNotIn('unit',b)
        self.assertEqual(d['labels'][0]['status'],'DISPLAY_ONLY')

    def test_unknown_binary_and_truncated_record_never_create_points(self):
        for data in [b'not DSP'+framed('X')+framed('PV'),bytes.fromhex('db34000000009311')+framed('X')[:-1],b'']:
            self.assertEqual(parse_dsp(data,'unknown')['bindings'],[])

    def test_empty_template_binding_is_unverified_and_script_never_executed(self):
        script='If self.value = 1 Then\r\n self.value = 2\r\nEnd If'
        d=parse_dsp(bytes.fromhex('db34000000009311')+framed('')+framed('PV')+framed('shape')+framed(script),'self.dsp')
        self.assertEqual(d['bindings'],[]);self.assertEqual(len(d['unbound_properties']),1)
        self.assertFalse(d['execution']);self.assertEqual(d['scripts'][0]['status'],'STATIC_SCRIPT_NOT_EXECUTED')

    def test_registration_secrets_are_metadata_only_even_in_explicit_selection(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'.test-temp') as tmp:
            p=Path(tmp)/'business';p.mkdir();(p/'RegistrationCode.hrc').write_text('do not read')
            with patch.object(Path,'open',side_effect=AssertionError('secret content read')):
                result=inventory(p,authorized_copy=True,sanitized_files=['RegistrationCode.hrc'])
            self.assertIsNone(result['files'][0]['sha256'])


class H2StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'.test-temp');self.path=Path(self.tmp.name)/'test.sqlite3';self.store=Store(self.path)
    def tearDown(self):self.store.close();self.tmp.cleanup()

    def test_actual_asset_model_and_many_to_many_static_bindings_no_samples(self):
        d=document(); second=deepcopy(d['displays'][0]);second['file']='fixture/302-SECOND.dsp'
        for b in second['bindings']:
            for e in b['evidence']:e['file']=second['file']
        d['displays'].append(second)
        result=Engineering(self.store).commit(parse(d),True)
        self.assertEqual(result['points_added'],1)
        point=self.store.points()[0];self.assertEqual(point['mapping']['evidence_level'],'CONTROLLER_LINK_FOUND')
        self.assertIsNone(point['mapping']['native_address']);self.assertEqual(point['unit'],'')
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM hw_bindings').fetchone()[0],2)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0],0)
        self.assertFalse(self.store.sources()[0]['enabled'])

    def test_repeat_preserves_review_and_changed_version_is_rejected(self):
        service=Engineering(self.store);p=parse();r=service.commit(p,True)
        bid=self.store.db.execute('SELECT id FROM hw_bindings').fetchone()[0]
        service.review_link(r['project_id'],{'binding_id':bid,'status':'REVIEWED','reviewer':'fixture','evidence':['self-owned source checked']})
        self.assertTrue(service.commit(p,True)['already_committed'])
        self.assertEqual(self.store.db.execute('SELECT review_status FROM hw_bindings').fetchone()[0],'REVIEWED')
        d=document();d['source_version']='changed'
        with self.assertRaises(ValueError):service.commit(parse(d),True)
        self.assertEqual(len(self.store.points()),1)

    def test_atomic_failure_rolls_back_schema_and_assets(self):
        with patch.object(self.store,'save_point',side_effect=RuntimeError('injected storage failure')):
            with self.assertRaises(RuntimeError):Engineering(self.store).commit(parse(),True)
        self.assertEqual(self.store.devices(),[])
        self.assertIsNone(self.store.db.execute("SELECT 1 FROM sqlite_master WHERE name='hw_projects'").fetchone())
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM topology_nodes').fetchone()[0],0)

    def test_namespace_and_case_difference_never_merge(self):
        d=document();d['displays'][0]['bindings'][0]['logical_name']='self_temp'
        b=d['displays'][0]['bindings'][0]['evidence'][0]
        b.update(text='self_temp',raw_hex=b'self_temp'.hex())
        service=Engineering(self.store);service.commit(parse(d),True)
        self.assertEqual(len(self.store.points()),2)
        d['source_key']='independent-source';service.commit(parse(d),True)
        self.assertEqual(len(self.store.points()),4)
        self.assertEqual(len({p['mapping']['mapping_id'] for p in self.store.points()}),4)

    def test_source_enable_point_rewrite_and_fake_sample_rejected(self):
        Engineering(self.store).commit(parse(),True);p=self.store.points()[0];s=self.store.sources()[0]
        with self.assertRaises(ValueError):self.store.save_source(dict(s,enabled=True,authorized=True))
        with self.assertRaises(ValueError):self.store.save_source(dict(s,config={'offline_engineering':True}))
        with self.assertRaises(ValueError):self.store.save_point(dict(p,enabled=True))
        with self.assertRaises(ValueError):self.store._reading({'point_id':p['id'],'device_id':p['device_id'],'source_id':s['id'],'value':1})

    def test_mutated_preview_or_missing_confirmation_rejected(self):
        service=Engineering(self.store);p=parse()
        with self.assertRaises(ValueError):service.commit(p,False)
        p['source_version']='tampered'
        with self.assertRaises(ValueError):service.commit(p,True)
        self.assertEqual(self.store.points(),[])

    def test_controller_tree_queries_only_explicit_same_project_links(self):
        service=Engineering(self.store);r=service.commit(parse(),True)
        node=next(n for n in service.tree(r['project_id'])['nodes'] if n['engineering_kind']=='controller')
        self.assertEqual(len(service.points(r['project_id'],node['id'])),1)
        with self.assertRaises(KeyError):service.points(r['project_id'],'foreign-node')

    def test_duplicate_point_definition_conflict_and_source_hash_mismatch_rejected(self):
        d=document();d['definitions'].append(deepcopy(d['definitions'][0]))
        with self.assertRaises(ValueError):parse(d)
        d=document();d['displays'][0]['sha256']='b'*64
        with self.assertRaises(ValueError):parse(d)
        with self.assertRaises(ValueError):parse_catalog({'content':json.dumps(document()),'endpoint':'forbidden'})
        d=document();d['displays'][0]['bindings'][0]['logical_name']='Changed'
        with self.assertRaises(ValueError):parse(d)

    def test_formal_database_commit_guard_and_restart_preserve_assets(self):
        service=Engineering(self.store);result=service.commit(parse(),True)
        with Store(self.path) as another:
            self.assertEqual(len(Engineering(another).points(result['project_id'])),1)
        with patch.object(self.store,'path',ROOT/'data/ecm.sqlite3'):
            with self.assertRaises(ValueError):service.commit(parse(),True)


class QDBTests(unittest.TestCase):
    def sample(self):
        p='EXCEL5000PointPoint';c='EXCEL5000PointController'
        return {'method':'INSTALLED_ACCESS_ODBC_READONLY_SELECT_ALLOWLIST','stored_queries_executed':False,
                'network_access':False,'sha256_before':'a'*64,'sha256_after':'a'*64,
                'queries':{'points':'SELECT approved columns FROM tbl00000','controllers':'SELECT approved columns FROM tbl00002'},
                'tables':{'items':[{'ItemID':5,'ItemName':'SELF_POINT','Mask':'P','TagDeleted':False,'ItemDescription':''},
                                   {'ItemID':2,'ItemName':'SELF_CONTROLLER','Mask':'C','TagDeleted':False,'ItemDescription':''}],
                          'classes':[{'Mask':'P','Class':p,'Version':'fixture'},{'Mask':'C','Class':c,'Version':'fixture'}],
                          'points':[{'ParentID':5,p+'UserAddress':'SELF_ADDRESS',p+'ControllerID':'SELF_CONTROLLER',p+'Excel5000ItemType':'Digital Input',p+'BACnetEnable':False}],
                          'controllers':[{'ParentID':2,c+'ControllerID':'0',c+'CbusNumber':0,c+'PointServerAlias':'SELF_FIXTURE'}]}}

    def test_exact_relational_join_keeps_raw_zero_false_and_unknown_units(self):
        r=normalize_selection(self.sample(),'self.qdb');p=r['definitions'][0]
        self.assertEqual(p['controller_link_status'],'CONTROLLER_LINK_FOUND')
        self.assertIsNone(p['unit']);self.assertIsNone(p['scaling']);self.assertEqual(p['communication_address_status'],'UNVERIFIED')
        self.assertIs(p['raw_fields']['EXCEL5000PointPointBACnetEnable'],False)
        self.assertEqual(r['controllers'][0]['cbus_number'],0);self.assertEqual(r['controllers'][0]['configuration_id'],'0')
        self.assertIsNone(p['evidence'][0]['byte_offset']);self.assertEqual(p['evidence'][0]['record_key'],{'ParentID':5})

    def test_wrong_class_dangling_record_and_changed_copy_rejected(self):
        for change in ('class','missing','hash','deleted','duplicate'):
            s=self.sample()
            if change=='class':s['tables']['classes'][0]['Class']='wrong'
            if change=='missing':s['tables']['items'].pop(0)
            if change=='hash':s['sha256_after']='b'*64
            if change=='deleted':s['tables']['items'][0]['TagDeleted']=True
            if change=='duplicate':s['tables']['points']*=2
            with self.subTest(change=change),self.assertRaises(ValueError):normalize_selection(s,'self.qdb')

    def test_case_only_controller_reference_never_promoted(self):
        s=self.sample();s['tables']['points'][0]['EXCEL5000PointPointControllerID']='self_controller'
        self.assertEqual(normalize_selection(s,'self.qdb')['definitions'][0]['controller_link_status'],'UNVERIFIED')

    def test_exported_script_field_is_rejected(self):
        s=self.sample();s['tables']['points'][0]['EXCEL5000PointPointScripts']='do not execute'
        with self.assertRaises(ValueError):normalize_selection(s,'self.qdb')


class H2HTTPTests(unittest.TestCase):
    def test_memory_preview_confirmation_query_and_api_isolation(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'.test-temp') as tmp:
            path=Path(tmp)/'web.sqlite3';server=Server(('127.0.0.1',0),path,{'honeywell_engineering':True})
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            url=f'http://127.0.0.1:{server.server_port}/api/v1/honeywell-engineering'
            def call(route,body=None,token=True):
                headers={'Content-Type':'application/json'}
                if token:headers['X-ECM-Token']=server.token
                req=Request(url+route,data=json.dumps(body).encode() if body is not None else None,headers=headers)
                with urlopen(req) as response:return json.load(response)
            try:
                before=hashlib.sha256(path.read_bytes()).hexdigest()
                preview=call('/import/preview',{'content':json.dumps(document())})
                self.assertFalse(preview['database_modified']);self.assertEqual(before,hashlib.sha256(path.read_bytes()).hexdigest())
                body={'preview_id':preview['preview_id'],'expected_sha256':preview['canonical_sha256'],'confirm':True}
                with self.assertRaises(HTTPError) as error:call('/import/commit',body,False)
                self.assertEqual(error.exception.code,403)
                with self.assertRaises(HTTPError):call('/import/commit',dict(body,confirm=False))
                result=call('/import/commit',body);points=call('/projects/'+result['project_id']+'/points')['items']
                self.assertEqual(len(points),1);self.assertIsNone(points[0]['value'])
                batch_url=url.replace('/honeywell-engineering','')+'/points/latest?ids='
                with urlopen(batch_url+quote(json.dumps([points[0]['point_id']]))) as response:
                    self.assertEqual(json.load(response)['items'],[{'point_id':points[0]['point_id'],'reading':None}])
                for invalid in ([],[points[0]['point_id']]*2,['missing-point']):
                    with self.assertRaises(HTTPError):urlopen(batch_url+quote(json.dumps(invalid)))
                self.assertTrue(call('/import/commit',body)['already_committed'])
                with self.assertRaises(HTTPError):call('/write',{'value':1})
                with self.assertRaises(HTTPError):call('/projects/'+result['project_id']+'/points/unrelated')
            finally:server.shutdown();server.server_close();thread.join(5)


if __name__=='__main__':unittest.main()
