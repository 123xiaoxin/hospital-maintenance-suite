"""Owned local test server and collector; keeps existing five LAB-UNIT point IDs."""
import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
import json
from pathlib import Path
import threading
import time
import math
from urllib.parse import urlsplit

from ..storage import Store, canonical_path, utc_now
from ..semantics import Semantics,point_contract,reading_contract
from ..topology import stable_id
from .lab_server import DynamicLabServer,LAB_TAGS,SCENARIOS
from .ua import ReadOnlyUA
from .model import normalize
from .persistence import ensure,ingest,current,read_store

ROOT=Path(__file__).resolve().parents[2]


class LabRuntime:
    def __init__(self,db_path,directory,opc_port=0,period=1,stale_seconds=5):
        self.db_path=canonical_path(db_path)
        if self.db_path.is_relative_to(ROOT/'data') or self.db_path.is_relative_to(ROOT/'artifacts/wincc-engineering-20261014'):
            raise ValueError('v0.3 refuses formal and phase-three databases; use an independent copy')
        self.directory=canonical_path(directory)
        if not self.directory.is_relative_to(self.db_path.parent):
            raise ValueError('Disposable OPC certificates must remain beside the isolated database')
        self.period,self.stale_seconds=period,stale_seconds
        if type(stale_seconds) not in (int,float) or not math.isfinite(stale_seconds) or not period*2<=stale_seconds<=60:
            raise ValueError('Stale threshold must be at least two periods and at most 60 seconds')
        self._lock=threading.Lock()
        self.state='STOPPED'
        self.error=''
        self.statistics={'samples_added':0,'duplicates':0,'out_of_order':0,'reconnects':0,'storage_failures':0,'read_failures':0}
        self._collect_task=None
        self._loop=None
        self._driver=None
        self._last_persist=time.monotonic()
        self._closing=False
        self.points=[]
        self.source_id=None
        with read_store(self.db_path) as store:
            rows=store.db.execute('SELECT v.point_id,v.raw_row FROM wincc_variables v JOIN wincc_projects p ON p.id=v.project_id WHERE p.status=\'COMMITTED\'').fetchall()
            selected={json.loads(r['raw_row'])['wincc_variable_name']:store.point(r['point_id']) for r in rows if json.loads(r['raw_row'])['wincc_variable_name'] in LAB_TAGS}
            if sum(json.loads(r['raw_row'])['wincc_variable_name'] in LAB_TAGS for r in rows)!=5:
                raise ValueError('Ambiguous LAB-UNIT engineering source; do not merge projects by name')
            if len(selected)!=5:raise ValueError('Require exactly the existing five LAB-UNIT engineering points')
            self.points=[selected[tag] for tag in LAB_TAGS]
            if len({p['device_id'] for p in self.points})!=1:raise ValueError('LAB-UNIT point ownership inconsistent')
            self.source_id=stable_id('OPCLAB',self.points[0]['device_id'],'lab-unit-v03')
            existing=store.db.execute('SELECT config FROM data_sources WHERE id=?',(self.source_id,)).fetchone()
            if existing and opc_port==0:opc_port=urlsplit(json.loads(existing['config'])['endpoint']).port
        self.lab=DynamicLabServer(self.directory,opc_port,period)
        self._ready=threading.Event()
        self._boot_error=None
        self._thread=threading.Thread(target=self._worker,name='ECM-v03-local-opc',daemon=True)
        self._thread.start()
        if not self._ready.wait(15):raise RuntimeError('Local lab startup timed out')
        if self._boot_error:raise self._boot_error

    def _worker(self):
        loop=asyncio.new_event_loop()
        self._loop=loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self.lab.start())
            self._bind_existing_points()
            self._ready.set()
            loop.run_forever()
        except BaseException as exc:
            self._boot_error=exc
            self._ready.set()
        finally:
            loop.run_until_complete(self._cleanup())
            pending=[t for t in asyncio.all_tasks(loop) if not t.done()]
            for task in pending:task.cancel()
            if pending:loop.run_until_complete(asyncio.gather(*pending,return_exceptions=True))
            loop.close()

    def _bind_existing_points(self):
        config=dict(self.lab.config,v03_lab_runtime=True,read_only=True,production_enabled=False,
                    owned_mapping_ids=[p['mapping']['mapping_id'] for p in self.points])
        with Store(self.db_path) as store,store.transaction():
            ensure(store)
            store.db.execute('DROP TRIGGER IF EXISTS v03_test_reject_readings')
            old=store.db.execute('SELECT config FROM data_sources WHERE id=?',(self.source_id,)).fetchone()
            if old and json.loads(old['config'])['endpoint']!=config['endpoint']:
                raise ValueError('Existing transport endpoint differs; use an independent lab copy')
            store.save_source({'id':self.source_id,'device_id':self.points[0]['device_id'],'driver_id':'opc_ua',
                'config':config,'enabled':False,'authorized':False,'interval_seconds':self.period,'timeout_seconds':1})
            for point,tag in zip(self.points,LAB_TAGS):
                actual=store.point(point['id'])
                if actual['mapping'].get('v03_lab_binding'):
                    if actual['source_id']!=self.source_id:raise ValueError('Transport source identity changed')
                    continue
                mapping=dict(actual['mapping'],v03_lab_binding=True,read_only=True,
                    node_id=self.lab.nodes[tag].nodeid.to_string(),value_domain='OPC_RAW_VALUE',
                    transport_origin='SIMULATED',original_engineering_source_id=actual['source_id'])
                store.save_point(dict(actual,source_id=self.source_id,mapping=mapping,
                                      mapping_version=actual['mapping_version']+1,enabled=False))
                Semantics(store).record(store.point(point['id']))
            self.points=[store.point(p['id']) for p in self.points]
            store._audit('bind_local_opc_lab','data_source',self.source_id,{'point_ids':[p['id'] for p in self.points],
                          'production':False,'physical_identity_status':'UNVERIFIED'})

    def _submit(self,coro,timeout=15):
        if self._closing or self._loop is None:
            coro.close();raise RuntimeError('Local lab closed')
        task=asyncio.run_coroutine_threadsafe(coro,self._loop)
        try:return task.result(timeout)
        except FutureTimeout:
            task.cancel();raise TimeoutError('Bounded lab operation timed out') from None

    def status(self):
        state,error=self.state,self.error
        if state=='RUNNING' and time.monotonic()-self._last_persist>self.stale_seconds:
            state,error='STALE','NO_RECENT_DATABASE_SAMPLE'
        return {'enabled':True,'state':state,'error':error,'protocol':'opc_ua','data_origin':'SIMULATED',
            'production_enabled':False,'read_only':True,'endpoint':self.lab.endpoint,
            'server_running':self.lab.server is not None,'scenario':self.lab.scenario,
            'mode':getattr(self,'mode','subscription'),'period_seconds':self.period,'stale_seconds':self.stale_seconds,
            'source_id':self.source_id,'node_ids':[p['mapping']['node_id'] for p in self.points],
            'mapping_ids':[p['mapping']['mapping_id'] for p in self.points],
            'security_policy':'Basic256Sha256','security_mode':'SignAndEncrypt',
            'asyncua_version':'2.0.1','statistics':dict(self.statistics),
            'dropped_notifications':self._driver.dropped_notifications if self._driver else 0,
            'thread_alive':self._thread.is_alive()}

    def start(self,confirm,mode='subscription'):
        if confirm is not True or mode not in ('poll','subscription'):
            raise ValueError('Confirm the owned SIMULATED local fixture and choose poll/subscription')
        return self._submit(self._start(mode))

    async def _start(self,mode):
        await self._stop()
        with Store(self.db_path) as store:
            source=store.source(self.source_id)
            store.save_source(dict(source,authorized=True,enabled=False))
        self.mode=mode
        self.state,self.error='CONNECTING',''
        self._collect_task=asyncio.create_task(self._collect(),name='ecm-opc-lab-collect')
        return self.status()

    def stop(self):return self._submit(self._stop())

    async def _stop(self):
        task,self._collect_task=self._collect_task,None
        if task:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        self.state,self.error='STOPPED','LOCAL_TEST_COLLECTION_STOPPED'
        with Store(self.db_path) as store:
            source=store.source(self.source_id)
            store.save_source(dict(source,authorized=False,enabled=False))
        return self.status()

    def scenario(self,scenario):
        if scenario not in SCENARIOS:raise ValueError('Only predeclared local test fixture scenarios')
        return self._submit(self._scenario(scenario))

    async def _scenario(self,scenario):
        with Store(self.db_path) as store,store.transaction():
            store.db.execute('DROP TRIGGER IF EXISTS v03_test_reject_readings')
            if scenario=='storage_failure':
                quoted_id=self.source_id.replace("'","''")
                store.db.execute("CREATE TRIGGER v03_test_reject_readings BEFORE INSERT ON readings WHEN NEW.source_id='"+quoted_id+"' BEGIN SELECT RAISE(ABORT,'isolated test database write failure'); END")
            store._audit('local_opc_fixture_scenario','data_source',self.source_id,{'scenario':scenario,'production':False})
        return await self.lab.set_scenario(scenario)

    def _persist(self,rows,event_id=None):
        by_id={p['id']:p for p in self.points}
        normalized=[normalize(by_id[row['point_id']],row,self.source_id,'opc_ua',
                              stale_seconds=self.stale_seconds,event_id=event_id) for row in rows]
        try:
            with Store(self.db_path) as store:result=ingest(store,normalized)
        except Exception as exc:
            self.statistics['storage_failures']+=1
            self.state,self.error='STORAGE_ERROR',str(exc)
            raise
        self.statistics['samples_added']+=result['added']
        self.statistics['duplicates']+=result['duplicates']
        self.statistics['out_of_order']+=result['out_of_order']
        if result['added']:self._last_persist=time.monotonic()
        return result

    async def _collect(self):
        while True:
            driver=None
            try:
                with read_store(self.db_path) as store:
                    if not store.source(self.source_id)['authorized']:
                        self.state,self.error='STOPPED','AUTHORIZATION_REVOKED';return
                driver=ReadOnlyUA(dict(self.lab.config,timeout=1))
                self._driver=driver
                self.state='CONNECTING'
                await driver.connect()
                self.statistics['reconnects']+=1
                queue=asyncio.Queue(maxsize=100)
                if self.mode=='subscription':
                    await driver.subscribe(self.points,queue.put_nowait,int(self.period*1000),20)
                while True:
                    with read_store(self.db_path) as store:
                        if not store.source(self.source_id)['authorized']:
                            self.state,self.error='STOPPED','AUTHORIZATION_REVOKED';return
                    # A batch read is also a bounded transport heartbeat for a subscription.
                    rows=await driver.read_points(self.points)
                    if self.mode=='subscription':
                        notifications=[]
                        while not queue.empty() and len(notifications)<100:
                            notifications.append(queue.get_nowait())
                        if notifications:self._persist(notifications)
                    self._persist(rows)
                    self.state,self.error='RUNNING',''
                    await asyncio.sleep(self.period)
            except asyncio.CancelledError:raise
            except Exception as exc:
                if self.state!='STORAGE_ERROR':
                    self.statistics['read_failures']+=1
                    self.state,self.error='DISCONNECTED',type(exc).__name__+': '+str(exc)
                    try:
                        self._persist([{'point_id':p['id'],'raw_value':None,'raw_type':'Null',
                            'source_status_code':None,'quality':'bad','error':self.error,
                            'source_timestamp':None,'server_timestamp':None} for p in self.points],event_id=utc_now())
                    except Exception:pass
                await asyncio.sleep(min(2,self.period))
            finally:
                if driver:await driver.disconnect()
                self._driver=None

    def view(self):
        status=self.status()
        with read_store(self.db_path) as store:
            points=[point_contract(store.point(p['id'])) for p in self.points]
            return {'status':status,'equipment_name':'LAB-UNIT','points':points,
                'current':{p['id']:current(store,p['id'],runtime=status,stale_seconds=self.stale_seconds) for p in points}}

    async def _cleanup(self):
        if self._collect_task:
            self._collect_task.cancel();await asyncio.gather(self._collect_task,return_exceptions=True)
        if self._driver:await self._driver.disconnect()
        try:
            with Store(self.db_path) as store:
                source=store.source(self.source_id)
                store.save_source(dict(source,authorized=False,enabled=False))
        except Exception:
            self.error='LOCAL_LAB_DATABASE_UNAVAILABLE_AT_SHUTDOWN'
        self.state='STOPPED'
        await self.lab.stop()

    def close(self):
        if self._closing:return
        self._closing=True
        if self._loop and self._loop.is_running():
            future=asyncio.run_coroutine_threadsafe(self._cleanup(),self._loop)
            try:future.result(10)
            finally:self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)
        if self._thread.is_alive():raise RuntimeError('OPC lab resource teardown failed')
