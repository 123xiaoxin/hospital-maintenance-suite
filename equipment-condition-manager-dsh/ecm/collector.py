"""Browser-independent collection with a database lease and bus serialization."""
import asyncio
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from uuid import uuid4

from .storage import Store
from .drivers.registry import Registry
from .honeywell.simulation import SiteRuntime

LOG = logging.getLogger('ecm.collector')


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


class Collector:
    def __init__(self, db_path, registry=None):
        self.db_path = db_path
        self.registry = registry or Registry()
        self.simulation = SiteRuntime(db_path)
        self.owner = uuid4().hex
        self.thread = None
        self.stopping = threading.Event()
        self.lock = threading.RLock()
        self.info = {'running': False, 'manual_running': False, 'error': '', 'sources': {}, 'last_run': None}
        self.operation = threading.Lock()
        with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS ecm_collector_lease (
              singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner TEXT NOT NULL, expires_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS ecm_collection_runs (
              id TEXT PRIMARY KEY, source_id TEXT NOT NULL, status TEXT NOT NULL,
              started_at TEXT NOT NULL, finished_at TEXT, error TEXT NOT NULL, reading_count INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS ix_ecm_runs_time ON ecm_collection_runs(started_at);
            ''')

    def _claim(self):
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT owner,expires_at FROM ecm_collector_lease WHERE singleton=1').fetchone()
            if row and row[0] != self.owner and row[1] > time.time():
                raise ValueError('另一个 ECM 采集器正在运行')
            db.execute('INSERT OR REPLACE INTO ecm_collector_lease VALUES(1,?,?)', (self.owner, time.time()+30))

    def _heartbeat(self):
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            changed = db.execute('UPDATE ecm_collector_lease SET expires_at=? WHERE singleton=1 AND owner=?',
                                 (time.time()+30, self.owner)).rowcount
            if not changed:
                raise RuntimeError('采集器运行锁已丢失')

    def _release(self):
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            db.execute('DELETE FROM ecm_collector_lease WHERE owner=?', (self.owner,))

    def status(self):
        with self.lock:
            result = json.loads(json.dumps(self.info))
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.row_factory = sqlite3.Row
            result['runs'] = [dict(r) for r in db.execute('SELECT * FROM ecm_collection_runs ORDER BY started_at DESC LIMIT 50')]
            lease = db.execute('SELECT owner,expires_at FROM ecm_collector_lease WHERE singleton=1').fetchone()
            result['active_elsewhere'] = bool(lease and lease['owner'] != self.owner and lease['expires_at'] > time.time())
        return result

    def start(self):
        with self.lock:
            if self.info['running'] or self.thread and self.thread.is_alive():
                raise ValueError('采集器已在运行')
            if self.operation.locked():
                raise ValueError('手动采集正在运行，请等待完成')
            store = Store(self.db_path)
            try:
                if not self._eligible_sources(store):
                    raise ValueError('没有已授权且启用、具有测点的运行中数据源')
            finally:
                store.close()
            self._claim()
            self.stopping.clear()
            self.info.update(running=True, error='')
            self.thread = threading.Thread(target=self._thread_main, name='ecm-collector', daemon=True)
            self.thread.start()
        return self.status()

    def stop(self):
        self.stopping.set()
        thread = self.thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=12)
        if thread and thread.is_alive():
            raise ValueError('正在关闭连接，请稍后再次查看采集状态')
        if self.operation.locked():
            if not self.operation.acquire(timeout=12):
                raise ValueError('正在停止手动采集，请稍后再次查看采集状态')
            self.operation.release()
        return self.status()

    def _thread_main(self):
        try:
            asyncio.run(self._schedule())
        except Exception as error:
            with self.lock:
                self.info['error'] = type(error).__name__ + ': ' + str(error)
            LOG.error('Collector terminated: %s', type(error).__name__)
        finally:
            self._release()
            with self.lock:
                self.info['running'] = False

    async def _schedule(self):
        pending, due, failures, buses, devices_locks = {}, {}, {}, {}, {}
        heartbeat = 0
        try:
            while not self.stopping.is_set():
                if time.monotonic() >= heartbeat:
                    self._heartbeat()
                    heartbeat = time.monotonic()+5
                store = Store(self.db_path)
                try:
                    devices = {d['id']: d for d in store.devices()}
                    sources = store.sources()
                finally:
                    store.close()
                for source in sources:
                    sid = source['id']
                    if sid in pending and pending[sid].done():
                        ok = await pending.pop(sid)
                        failures[sid] = 0 if ok else failures.get(sid, 0)+1
                        interval = float(source.get('interval_seconds', 60))
                        delay = interval if ok else min(300, interval * 2**min(failures[sid], 6))
                        due[sid] = time.monotonic()+delay
                        with self.lock:
                            self.info['sources'].setdefault(sid, {})['retry_in_seconds'] = delay
                    if (not source.get('enabled') or not source.get('authorized') or
                            not devices.get(source['device_id'], {}).get('enabled', True) or
                            self._simulation_paused(source) or
                            source['driver_id'] == 'csv' or sid in pending or time.monotonic() < due.get(sid, 0)):
                        continue
                    bus = self._bus(source)
                    pending[sid] = asyncio.create_task(self._collect(source, buses.setdefault(bus, asyncio.Lock()),
                                                        devices_locks.setdefault(source['device_id'], asyncio.Lock())))
                await asyncio.sleep(.2)
        finally:
            for task in pending.values():
                task.cancel()
            if pending:
                await asyncio.gather(*pending.values(), return_exceptions=True)

    @staticmethod
    def _bus(source):
        config = source['config']
        if source['driver_id'] == 'modbus_rtu':
            port = str(config.get('port', config.get('com_port', config.get('serial_port', '')))).strip().upper()
            return 'serial:'+port.removeprefix('\\\\.\\')
        # All configured sources on the same device share a lock.
        return 'device:'+source['device_id']

    def _simulation_paused(self, source):
        return source['driver_id'] == 'simulation_site' and not self.simulation.status(
            source['config'].get('site_id', 'honeywell-demo'))['running']

    def _eligible_sources(self, store, source_id=None, source_ids=None):
        devices = {d['id']: d for d in store.devices()}
        mapped = {p.get('source_id') for p in store.points() if p.get('enabled', True)}
        return [s for s in store.sources() if (not source_id or s['id'] == source_id) and
                (source_ids is None or s['id'] in source_ids) and s.get('enabled') and
                s.get('authorized') and s['driver_id'] != 'csv' and s['id'] in mapped and
                devices.get(s['device_id'], {}).get('enabled', True) and not self._simulation_paused(s)]

    async def _collect(self, source, bus_lock, device_lock=None):
        async with device_lock or asyncio.Lock():
            async with bus_lock:
                return await self._collect_locked(source)

    async def _collect_locked(self, source):
        sid, run_id, started = source['id'], uuid4().hex, stamp()
        driver = None
        points = []
        fresh = source
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute('INSERT INTO ecm_collection_runs VALUES(?,?,?,?,?,?,?)', (run_id, sid, 'running', started, None, '', 0))
        try:
            store = Store(self.db_path)
            try:
                # Recheck authorization immediately before any communication.
                fresh = store.source(sid)
                if not fresh['enabled'] or not fresh['authorized']:
                    raise ValueError('数据源未授权或未启用')
                if not store.device(fresh['device_id']).get('enabled', True):
                    raise ValueError('设备已停用')
                if self._simulation_paused(fresh):
                    raise ValueError('模拟现场已暂停，不产生新采样')
                if self._bus(fresh) != self._bus(source):
                    raise ValueError('排队后通信端口已改变，等待下一轮重新调度')
                points = [p for p in store.points(fresh['device_id']) if p.get('enabled', True) and p.get('source_id') == sid]
            finally:
                store.close()
            if not points:
                raise ValueError('没有已启用且已映射的测点')
            config = dict(fresh['config'], authorized=True, timeout=min(10, float(fresh.get('timeout_seconds', 3))))
            if fresh['driver_id'] == 'simulation_site':
                config['db_path'] = str(self.db_path)
            driver = self.registry.create(fresh['driver_id'], config)
            timeout = min(10, float(fresh.get('timeout_seconds', 3)))
            await asyncio.wait_for(driver.connect(), timeout)
            rows = await asyncio.wait_for(driver.read_points(points), timeout)
            lookup = {p['id']: p for p in points}
            if (not isinstance(rows, list) or len(rows) != len(lookup) or
                    any(not isinstance(r, dict) for r in rows) or set(r.get('point_id') for r in rows) != set(lookup)):
                raise ValueError('驱动返回的测点集合不完整或不匹配')
            for index, row in enumerate(rows):
                point = lookup[row['point_id']]
                row.update(device_id=fresh['device_id'], source_id=sid, source_type=fresh['driver_id'],
                           unit=point['unit'], mapping_version=point['mapping_version'], ingested_at=stamp(),
                           idempotency_key=f'{run_id}:{row["point_id"]}:{index}')
            store = Store(self.db_path)
            try:
                count = store.insert_readings(rows)['imported']
            finally:
                store.close()
            failed = [r for r in rows if r['quality'] == 'bad']
            if failed:
                details = '; '.join(str(r['point_id'])+': '+str(r.get('error', '质量标记 bad')) for r in failed)[:4000]
                self._finish(run_id, sid, 'failed', f'{len(failed)} 个测点读取失败；{details}', count)
                return False
            self._finish(run_id, sid, 'success', '', count)
            return True
        except asyncio.CancelledError:
            self._finish(run_id, sid, 'cancelled', '采集已停止', 0)
            raise
        except Exception as error:
            count = 0
            if fresh['driver_id'] == 'simulation_site' and self._simulation_paused(fresh):
                # A deliberate pause is not a failed hardware measurement.
                self._finish(run_id, sid, 'paused', '模拟现场已暂停，保留最近采样', 0)
                return True
            # A failed attempt produces null/bad records, never the previous good value.
            if driver and points:
                failures = [{'device_id': fresh['device_id'], 'point_id': p['id'], 'source_id': sid,
                             'source_type': fresh['driver_id'], 'value': None, 'raw_value': None,
                             'quality': 'bad', 'unit': p['unit'], 'observed_at': stamp(), 'ingested_at': stamp(),
                             'mapping_version': p['mapping_version'], 'idempotency_key': f'{run_id}:failed:{p["id"]}'} for p in points]
                failed_store = Store(self.db_path)
                try:
                    count = failed_store.insert_readings(failures)['imported']
                except Exception:
                    LOG.error('Failure samples could not be recorded for source %s', sid)
                finally:
                    failed_store.close()
            self._finish(run_id, sid, 'failed', type(error).__name__+': '+str(error), count)
            LOG.warning('Read failed for source %s (%s)', sid, type(error).__name__)
            return False
        finally:
            if driver:
                try:
                    await asyncio.wait_for(driver.disconnect(), 2)
                except Exception:
                    LOG.warning('Driver disconnect failed for source %s', sid)

    def _finish(self, run_id, sid, status, error, count):
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute('UPDATE ecm_collection_runs SET status=?,finished_at=?,error=?,reading_count=? WHERE id=?',
                       (status, stamp(), error, count, run_id))
        with self.lock:
            self.info['last_run'] = stamp()
            self.info['sources'][sid] = {'status': status, 'error': error, 'last_run': stamp(), 'reading_count': count}

    def run_once(self, source_id=None, source_ids=None):
        if not self.operation.acquire(False):
            raise ValueError('已有手动采集任务正在运行')
        claimed = False
        try:
            if self.status()['running']:
                raise ValueError('请先停止周期采集器再执行单次采集')
            self._claim()
            claimed = True
            self.stopping.clear()
            with self.lock:
                self.info['manual_running'] = True
            store = Store(self.db_path)
            try:
                sources = self._eligible_sources(store, source_id, source_ids)
            finally:
                store.close()
            if not sources:
                raise ValueError('没有已授权且启用的在线数据源')
            async def run_sources():
                for source in sources:
                    await self._collect(source, asyncio.Lock())
            async def run():
                task = asyncio.create_task(run_sources())
                heartbeat = 0
                try:
                    while not task.done():
                        if self.stopping.is_set():
                            task.cancel()
                            break
                        if time.monotonic() >= heartbeat:
                            self._heartbeat()
                            heartbeat = time.monotonic()+5
                        await asyncio.sleep(.05)
                    await asyncio.gather(task, return_exceptions=False)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            try:
                asyncio.run(run())
            except asyncio.CancelledError:
                pass
            with self.lock:
                self.info['manual_running'] = False
            return self.status()
        finally:
            with self.lock:
                self.info['manual_running'] = False
            if claimed:
                self._release()
            self.operation.release()
