"""Local Honeywell fixture using existing assets, transactions, envelopes and history."""
import asyncio
import math
from pathlib import Path
import threading
import time

from ..acquisition import ReadSession, capabilities, normalize_sample
from ..opc.persistence import current, ensure, ingest, read_store
from ..semantics import Semantics, point_contract
from ..storage import Store, canonical_path, utc_now
from ..topology import Topology, stable_id
from .monitor import CONFIG, POINTS, SCENARIOS, HoneywellSimulationDriver

ROOT = Path(__file__).resolve().parents[2]
NAMESPACE = 'honeywell-simulated-monitor-v1'
DEVICE_ID = stable_id('HWDEV', NAMESPACE, 'equipment-1')
SOURCE_ID = stable_id('HWSRC', NAMESPACE, 'source-1')


def isolated_path(path):
    path = canonical_path(path)
    in_tests = path.is_relative_to(ROOT / '.test-temp')
    in_lab = path.is_relative_to(ROOT/'artifacts') and path.relative_to(ROOT/'artifacts').parts[0].startswith('honeywell-')
    if not (in_tests or in_lab) or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError('Honeywell laboratory requires a private copy under artifacts/honeywell-* or .test-temp')
    return path


def register(store, period):
    """Atomic, stable namespace; no name-based association with existing physical devices."""
    isolated_path(store.path)
    with store.transaction():
        ensure(store)
        if not store.db.execute('SELECT 1 FROM monitoring_devices WHERE id=?', (DEVICE_ID,)).fetchone():
            store.save_device({'id': DEVICE_ID, 'code': 'HW-SIM-LAB-1', 'name': 'Honeywell 模拟机组 H-LAB-1',
                               'manufacturer': 'Honeywell（实验分类）', 'model': 'SIMULATED',
                               'metadata': {'source_key': NAMESPACE, 'sample_origin': 'SIMULATED',
                                            'physical_identity_status': 'UNVERIFIED'}})
        else:
            if store.device(DEVICE_ID)['metadata'].get('source_key') != NAMESPACE:
                raise ValueError('Existing device identity conflict')
        store.save_source({'id': SOURCE_ID, 'device_id': DEVICE_ID, 'driver_id': 'honeywell_sim',
                           'config': dict(CONFIG), 'authorized': False, 'enabled': False,
                           'interval_seconds': period, 'timeout_seconds': .5})
        points = []
        for key, name, raw_type, normalized in POINTS:
            identity = stable_id('HWPT', NAMESPACE, key)
            mapping = {'mapping_id': stable_id('HWMAP', NAMESPACE, key), 'fixture_key': key,
                       'honeywell_lab_binding': True, 'semantic_status': 'UNVERIFIED',
                       'physical_role_status': 'UNVERIFIED', 'unit_status': 'UNVERIFIED',
                       'physical_address': None, 'native_tag': 'SIMULATED/'+key,
                       'type_conversion': {'ecm_representation': normalized}, 'raw_type': raw_type,
                       'business_names': [name], 'source_evidence': [{'kind': 'SELF_AUTHORED_FIXTURE',
                           'reference': 'ecm/honeywell/monitor.py:POINTS', 'version': 1}],
                       'value_domain': 'SIMULATED_ENGINEERING'}
            existing = store.db.execute('SELECT 1 FROM measurement_points WHERE id=?', (identity,)).fetchone()
            if existing:
                point = store.point(identity)
                if (point['mapping'] != mapping or point['source_id'] != SOURCE_ID or
                        point['device_id'] != DEVICE_ID or point['mapping_version'] != 1):
                    raise ValueError('Existing laboratory mapping changed; manual review required')
            else:
                point = store.save_point({'id': identity, 'device_id': DEVICE_ID, 'name': name,
                    'source_id': SOURCE_ID, 'quantity': 'unknown', 'unit': '', 'enabled': False,
                    'mapping': mapping, 'mapping_version': 1})
                Semantics(store).record(point)
            points.append(point)
        topology = Topology(store)
        parent = None
        for external, kind, name, model in (
                ('gateway', 'gateway', 'BNA-2CS（模拟配置）', 'BNA-2CS'),
                ('channel', 'channel', '实验通道（无现场地址）', ''),
                ('controller', 'controller', 'XL50A-UPC（模拟配置）', 'XL50A-UPC'),
                ('equipment-1', 'equipment', 'Honeywell 模拟机组 H-LAB-1', '')):
            node = topology.save_node({'source_key': NAMESPACE, 'external_id': external, 'kind': kind,
                'name': name, 'model': model, 'mode': 'simulation', 'protocol': 'honeywell_sim',
                'identification_status': 'identified', 'confirmed': False,
                'device_id': DEVICE_ID if kind == 'equipment' else None,
                'metadata': {'physical_identity_status': 'UNVERIFIED', 'data_origin': 'SIMULATED'},
                'evidence': [{'kind': 'simulation', 'reference': NAMESPACE}]})
            if parent:
                topology.save_relationship({'source_id': parent, 'target_id': node['id'],
                    'relation_type': 'contains', 'confirmation_status': 'unconfirmed',
                    'evidence': [{'kind': 'simulation', 'reference': NAMESPACE}]})
            parent = node['id']
        for point in points:
            node = topology.save_node({'source_key': NAMESPACE, 'external_id': point['id'], 'kind': 'point',
                'name': point['name'], 'mode': 'simulation', 'identification_status': 'identified',
                'confirmed': False, 'point_id': point['id'], 'protocol': 'honeywell_sim',
                'metadata': {'physical_identity_status': 'UNVERIFIED', 'data_origin': 'SIMULATED'},
                'evidence': point['mapping']['source_evidence']})
            topology.save_relationship({'source_id': parent, 'target_id': node['id'], 'relation_type': 'has_point',
                'confirmation_status': 'unconfirmed', 'evidence': point['mapping']['source_evidence']})
        return points


class HoneywellRuntime:
    def __init__(self, db_path, period=1, stale_seconds=5):
        self.db_path = isolated_path(db_path)
        if (type(period) not in (int, float) or not math.isfinite(period) or not .1 <= period <= 10 or
                type(stale_seconds) not in (int, float) or not math.isfinite(stale_seconds) or
                not 2*period <= stale_seconds <= 60):
            raise ValueError('Period .1..10 s; stale threshold 2 periods..60 s')
        self.period, self.stale_seconds = period, stale_seconds
        with Store(self.db_path) as store:
            self.points = register(store, period)
        self.source_id = SOURCE_ID
        self.state, self.error = 'STOPPED', ''
        self.scenario_name = 'normal'
        self._thread = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._last_persist = time.monotonic()
        self.statistics = {'samples_added': 0, 'duplicates': 0, 'read_failures': 0, 'storage_failures': 0}

    def status(self):
        state, error = self.state, self.error
        if state == 'RUNNING' and time.monotonic()-self._last_persist > self.stale_seconds:
            state, error = 'STALE', 'NO_NEW_SAMPLE'
        return dict(capabilities('honeywell_sim'), enabled=True, state=state, error=error,
            source_id=SOURCE_ID, device_id=DEVICE_ID, sample_origin='SIMULATED', data_origin='SIMULATED',
            period_seconds=self.period, stale_seconds=self.stale_seconds, scenario=self.scenario_name,
            statistics=dict(self.statistics), thread_alive=bool(self._thread and self._thread.is_alive()))

    def start(self, confirm):
        if confirm is not True:
            raise ValueError('Explicit confirmation of SIMULATED data required')
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.status()
            with Store(self.db_path) as store:
                store.save_source(dict(store.source(SOURCE_ID), authorized=True))
            self._stop.clear()
            self.state, self.error = 'CONNECTING', ''
            self._thread = threading.Thread(target=lambda: asyncio.run(self._collect()),
                                            name='ECM-Honeywell-simulation', daemon=True)
            self._thread.start()
            return self.status()

    async def _collect(self):
        adapter = HoneywellSimulationDriver(dict(CONFIG))
        session = ReadSession(adapter, self.points, SOURCE_ID, 'honeywell_sim', stale_seconds=self.stale_seconds)
        ids = [p['id'] for p in self.points]
        try:
            await session.connect()
            while not self._stop.is_set():
                with read_store(self.db_path) as store:
                    if not store.source(SOURCE_ID)['authorized']:
                        self.state, self.error = 'STOPPED', 'AUTHORIZATION_REVOKED'
                        return
                adapter.scenario = self.scenario_name
                read_error = ''
                try:
                    samples = await session.read_points(ids)
                except Exception as exc:
                    read_error = 'SIMULATED_TIMEOUT' if isinstance(exc, TimeoutError) else str(exc)
                    self.statistics['read_failures'] += 1
                    samples = [normalize_sample(p, {'point_id': p['id'], 'quality': 'bad', 'error': read_error},
                        SOURCE_ID, 'honeywell_sim', domain='SIMULATED_ENGINEERING') for p in self.points]
                try:
                    with Store(self.db_path) as store:
                        result = ingest(store, samples)
                    self.statistics['samples_added'] += result['added']
                    self.statistics['duplicates'] += result['duplicates']
                    if result['added']:
                        self._last_persist = time.monotonic()
                    self.state, self.error = ('DISCONNECTED', read_error) if read_error else ('RUNNING', '')
                except Exception as exc:
                    self.statistics['storage_failures'] += 1
                    self.state, self.error = 'STORAGE_ERROR', type(exc).__name__
                # Wake frequently enough to release the owned session promptly on shutdown.
                deadline = time.monotonic()+self.period
                while not self._stop.is_set() and time.monotonic() < deadline:
                    await asyncio.sleep(min(.05, max(0, deadline-time.monotonic())))
        except Exception as exc:
            self.state, self.error = 'ERROR', type(exc).__name__
        finally:
            await session.disconnect()

    def scenario(self, value):
        if value not in SCENARIOS:
            raise ValueError('Only declared in-process fault scenarios are available')
        self.scenario_name = value
        return self.status()

    def stop(self):
        with self._lock:
            self._stop.set()
            if self._thread:
                self._thread.join(5)
                if self._thread.is_alive():
                    raise RuntimeError('Simulation worker did not release resources')
            with Store(self.db_path) as store:
                store.save_source(dict(store.source(SOURCE_ID), authorized=False))
            self.state, self.error = 'STOPPED', 'SIMULATED_COLLECTION_STOPPED'
            return self.status()

    def close(self):
        self.stop()

    def view(self):
        status = self.status()
        with read_store(self.db_path) as store:
            points = [point_contract(store.point(p['id'])) for p in self.points]
            return {'status': status, 'device': store.device(DEVICE_ID), 'points': points,
                    'tree': [n for n in Topology(store).nodes() if n['source_key'] == NAMESPACE],
                    'current': {p['id']: current(store, p['id'], runtime=status,
                                stale_seconds=self.stale_seconds) for p in points}}
