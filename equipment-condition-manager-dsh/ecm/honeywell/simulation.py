"""Explicitly simulated BNA/XL50 site and restart-safe laboratory run state."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from ..drivers.base import utc_now

DEFAULT_SITE = 'honeywell-demo'
POINT_DEFINITIONS = (
    ('temperature', '手术室温度（模拟）', 'temperature', 'degC', 'analog'),
    ('humidity', '手术室湿度（模拟）', 'humidity', '%RH', 'analog'),
    ('fan', '风机运行（模拟）', 'state', 'state', 'binary'),
    ('chilled_valve', '冷水阀反馈（模拟）', 'position', '%', 'analog'),
    ('airflow_valve', '风量阀反馈（模拟）', 'position', '%', 'analog'),
    ('electric_heat', '电加热状态（模拟）', 'state', 'state', 'binary'),
    ('alarm', '报警状态（模拟）', 'state', 'state', 'binary'),
)


def site_identity(value=DEFAULT_SITE):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', value):
        raise ValueError('模拟现场 ID 必须为 1–80 位字母、数字、点、下划线或连字符')
    return value


class SiteRuntime:
    """One durable state per site, in the ECM database, with short connections."""
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS ecm_simulation_runtime(
                site_id TEXT PRIMARY KEY, running INTEGER NOT NULL CHECK(running IN(0,1)),
                started_at TEXT, last_update TEXT NOT NULL)''')

    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=10000')
        return db

    def status(self, site_id=DEFAULT_SITE):
        site_id = site_identity(site_id)
        with closing(self._connect()) as db:
            row = db.execute('SELECT * FROM ecm_simulation_runtime WHERE site_id=?', (site_id,)).fetchone()
        return {'site_id': site_id, 'running': bool(row['running']) if row else False,
                'started_at': row['started_at'] if row else None,
                'last_update': row['last_update'] if row else None, 'source_type': 'simulation'}

    def _set(self, site_id, running):
        site_id, now = site_identity(site_id), utc_now()
        with closing(self._connect()) as db, db:
            db.execute('''INSERT INTO ecm_simulation_runtime(site_id,running,started_at,last_update)
                VALUES(?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET running=excluded.running,
                started_at=CASE WHEN excluded.running=1 AND ecm_simulation_runtime.running=0
                THEN excluded.started_at ELSE ecm_simulation_runtime.started_at END,
                last_update=excluded.last_update''', (site_id, int(running), now if running else None, now))
        return self.status(site_id)

    def start(self, site_id=DEFAULT_SITE):
        return self._set(site_id, True)

    def stop(self, site_id=DEFAULT_SITE):
        return self._set(site_id, False)


def discover_site(config):
    """Identity and topology come from this fixture, never from IP enumeration."""
    site_id = site_identity(config.get('site_id', DEFAULT_SITE))
    evidence = [{'kind': 'simulation', 'reference': f'ECM deterministic fixture: {site_id}'}]
    records, relationships, points = [], [], []

    def node(external_id, kind, name, **fields):
        records.append({'external_id': external_id, 'kind': kind, 'name': name,
                        'protocol': 'simulation', 'identification_status': 'identified',
                        'evidence': evidence, 'metadata': {'simulation': True, 'site_id': site_id}, **fields})

    def relation(source, target, kind, status='unconfirmed', explanation=None):
        relationships.append({'source_external_id': source, 'target_external_id': target,
                              'relation_type': kind, 'confirmation_status': status,
                              'evidence': ([{'kind': 'simulation', 'reference': explanation}] if explanation else evidence)})

    node('interface', 'interface', '模拟现场网络（无物理网卡）', address='simulation://local')
    node('bna-01', 'gateway', 'Honeywell BNA-2CS（模拟）', manufacturer='Honeywell',
         model='Q7055A1015 / BNA-2CS', address='simulation://bna-01', interface_id='interface')
    relation('interface', 'bna-01', 'connected_to')
    for channel in (1, 2):
        node(f'channel-{channel}', 'channel', f'Channel {channel}（模拟 C-Bus）',
             protocol='excel5000_c_bus_simulation', address=f'simulation://channel/{channel}')
        relation('bna-01', f'channel-{channel}', 'contains')
    for index, channel in ((1, 1), (2, 1), (3, 2)):
        node(f'xl50-{index}', 'controller', f'XL50 控制器 {chr(64 + index)}（模拟）',
             manufacturer='Honeywell', model='XL50A-UPC', address=f'SIM-STATION-{index}',
             metadata={'simulation': True, 'site_id': site_id, 'program_id': f'SIM-OR-{index}'})
        relation(f'channel-{channel}', f'xl50-{index}', 'contains')
    # Unknown evidence is retained without inventing its manufacturer or bus.
    node('unidentified-01', 'controller', '待识别对象（模拟证据）', identification_status='unknown',
         evidence=[{'kind': 'simulation', 'reference': 'fixture fragment: identity=unavailable; channel=unknown'}])
    for index, controller in ((1, 1), (2, 1), (3, 2), (4, 3), (5, 3)):
        equipment_id = f'or-{index:02d}'
        node(equipment_id, 'equipment', f'手术室 {index:02d} 净化空调（模拟）',
             metadata={'simulation': True, 'site_id': site_id, 'equipment_id': equipment_id,
                       'driver_id': 'simulation_site', 'location': f'模拟手术室 {index:02d}'})
        relation(f'xl50-{controller}', equipment_id, 'controls')
        for key, name, quantity, unit, object_type in POINT_DEFINITIONS:
            point_id = f'{equipment_id}.{key}'
            # Room 02 alarm is supplied by another controller: many-to-many.
            point_controller = 'xl50-2' if index == 2 and key == 'alarm' else f'xl50-{controller}'
            user_address = f'SIM/{point_controller}/{equipment_id}/{key}'
            node(point_id, 'point', name, address=user_address)
            points.append({'external_id': point_id, 'equipment_external_id': equipment_id,
                           'controller_external_id': point_controller, 'name': name,
                           'user_address': user_address, 'object_type': object_type, 'quantity': quantity,
                           'unit': unit, 'mapping': {'simulation_key': key, 'user_address': user_address,
                                                    'site_id': site_id, 'equipment_id': equipment_id}})
            relation(equipment_id, point_id, 'has_point')
    relation('xl50-2', 'or-02', 'controls', explanation='模拟点表明确指定 or-02.alarm 来源控制器 xl50-2')
    relation('unidentified-01', 'or-05', 'controls', 'unknown',
             '模拟原始片段提及 or-05，但身份和控制关系未经核对；保持未知')
    return {'source_key': f'simulation:{site_id}', 'provider_id': 'simulation_honeywell',
            'mode': 'simulation', 'discovered_at': utc_now(), 'records': records,
            'relationships': relationships, 'points': points, 'samples': [],
            'raw_evidence': {'site_id': site_id, 'fixture_version': 1, 'simulated': True,
                             'network_scanned': False, 'hardware_verified': False,
                             'note': '模拟身份和拓扑；发现阶段不产生工况采样'}}
