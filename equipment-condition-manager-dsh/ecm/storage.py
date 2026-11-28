"""ECM's only persistence boundary. Each request owns a short-lived Store."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import math
import os
import sqlite3
from uuid import uuid4


QUALITIES = ('good', 'uncertain', 'stale', 'bad')


def canonical_path(value):
    # Some Windows sandbox mounts preserve '..' during Path.resolve().
    return Path(os.path.normpath(str(Path(value).resolve())))


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def normalize_time(value):
    try:
        if not isinstance(value, str) or 'T' not in value:
            raise ValueError()
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (ValueError, TypeError, OverflowError):
        raise ValueError('时间必须为带时区的 ISO 8601 时间') from None


def required_text(value, name, required=True, maximum=20000):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f'{name}为空或格式无效')
    return value.strip()


def json_text(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError):
        raise ValueError('JSON 必须包含有限且可序列化的值') from None


def reject_secrets(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in ('password', 'secret', 'token', 'api_key', 'credentials', 'credential') and item:
                raise ValueError('配置不能存储明文凭据；请使用凭据引用')
            reject_secrets(item)
    elif isinstance(value, list):
        for item in value:
            reject_secrets(item)


def boolean(value, name):
    if type(value) is not bool:
        raise ValueError(f'{name}必须为布尔值')
    return value


SCHEMA = '''
CREATE TABLE IF NOT EXISTS schema_versions(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ecm_limits(singleton INTEGER PRIMARY KEY CHECK(singleton=1),max_readings INTEGER NOT NULL CHECK(max_readings>0));
CREATE TABLE IF NOT EXISTS monitoring_devices(
 id TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
 manufacturer TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', firmware TEXT NOT NULL DEFAULT '',
 metadata TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN(0,1)));
CREATE TABLE IF NOT EXISTS data_sources(
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES monitoring_devices(id), driver_id TEXT NOT NULL,
 config TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), authorized INTEGER NOT NULL CHECK(authorized IN(0,1)),
 interval_seconds REAL NOT NULL CHECK(interval_seconds>0), timeout_seconds REAL NOT NULL CHECK(timeout_seconds>0),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, CHECK(enabled=0 OR authorized=1));
CREATE TABLE IF NOT EXISTS measurement_points(
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES monitoring_devices(id), name TEXT NOT NULL,
 quantity TEXT NOT NULL, unit TEXT NOT NULL, source_id TEXT REFERENCES data_sources(id), mapping TEXT NOT NULL,
 mapping_version INTEGER NOT NULL CHECK(mapping_version>0), enabled INTEGER NOT NULL CHECK(enabled IN(0,1)),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(device_id,name));
CREATE TABLE IF NOT EXISTS point_mappings(
 point_id TEXT NOT NULL REFERENCES measurement_points(id), version INTEGER NOT NULL, source_id TEXT REFERENCES data_sources(id),
 mapping TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(point_id,version));
CREATE TABLE IF NOT EXISTS device_profiles(
 id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0), schema_version INTEGER NOT NULL, driver_id TEXT NOT NULL,
 validation_status TEXT NOT NULL CHECK(validation_status IN('draft','tested','verified')), payload TEXT NOT NULL,
 payload_hash TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(id,version));
CREATE TABLE IF NOT EXISTS readings(
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES monitoring_devices(id), point_id TEXT NOT NULL REFERENCES measurement_points(id),
 value REAL, unit TEXT NOT NULL, raw_value TEXT NOT NULL, quality TEXT NOT NULL CHECK(quality IN('good','uncertain','stale','bad')),
 source_type TEXT NOT NULL, observed_at TEXT NOT NULL, ingested_at TEXT NOT NULL, mapping_version INTEGER NOT NULL,
 source_id TEXT NOT NULL REFERENCES data_sources(id), idempotency_key TEXT NOT NULL, UNIQUE(source_id,idempotency_key),
 FOREIGN KEY(point_id,mapping_version) REFERENCES point_mappings(point_id,version));
CREATE INDEX IF NOT EXISTS readings_point_time ON readings(point_id,observed_at,id);
CREATE INDEX IF NOT EXISTS readings_device_time ON readings(device_id,observed_at);
CREATE TABLE IF NOT EXISTS collection_runs(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES data_sources(id), started_at TEXT NOT NULL,
 finished_at TEXT, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', reading_count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS observations(
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES monitoring_devices(id), phenomenon TEXT NOT NULL,
 hypothesis TEXT NOT NULL DEFAULT '', conclusion TEXT NOT NULL DEFAULT '', status TEXT NOT NULL CHECK(status IN('pending','resolved')),
 observed_at TEXT NOT NULL, created_at TEXT NOT NULL, resolved_at TEXT, metadata TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS validation_records(
 id TEXT PRIMARY KEY, observation_id TEXT REFERENCES observations(id), device_id TEXT NOT NULL REFERENCES monitoring_devices(id),
 point_id TEXT REFERENCES measurement_points(id), profile_id TEXT, profile_version INTEGER, evidence TEXT NOT NULL,
 conclusion TEXT NOT NULL, verified_at TEXT NOT NULL, created_at TEXT NOT NULL,
 FOREIGN KEY(profile_id,profile_version) REFERENCES device_profiles(id,version));
CREATE TABLE IF NOT EXISTS external_asset_links(
 system TEXT NOT NULL, asset_id TEXT NOT NULL, device_id TEXT NOT NULL REFERENCES monitoring_devices(id),
 metadata TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, PRIMARY KEY(system,asset_id));
CREATE TABLE IF NOT EXISTS audit_log(
 id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
 payload TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS import_previews(
 id TEXT PRIMARY KEY, payload TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL, committed_at TEXT, commit_result TEXT);
CREATE TABLE IF NOT EXISTS migration_records(
 source_key TEXT PRIMARY KEY, source_hash TEXT NOT NULL, report TEXT NOT NULL, migrated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS legacy_settings(
 source_key TEXT PRIMARY KEY, payload TEXT NOT NULL);
'''


class Store:
    def __init__(self, db_path):
        self.path = canonical_path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA busy_timeout=10000')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=NORMAL')
        self.db.executescript(SCHEMA)
        with self.db:
            if 'enabled' not in {r['name'] for r in self.db.execute('PRAGMA table_info(monitoring_devices)')}:
                self.db.execute('ALTER TABLE monitoring_devices ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN(0,1))')
            self.db.execute('INSERT OR IGNORE INTO schema_versions VALUES(1,?)', (utc_now(),))
            self.db.execute('INSERT OR IGNORE INTO ecm_limits VALUES(1,100000)')
        from .schema_v02 import migrate_v02
        try:
            migrate_v02(self)
            from .schema_multivendor import migrate
            migrate(self)
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def transaction(self):
        nested = self.db.in_transaction
        savepoint = 'ecm_' + uuid4().hex
        self.db.execute('SAVEPOINT ' + savepoint if nested else 'BEGIN IMMEDIATE')
        try:
            yield self
        except BaseException:
            if nested:
                self.db.execute('ROLLBACK TO ' + savepoint)
                self.db.execute('RELEASE ' + savepoint)
            else:
                self.db.rollback()
            raise
        else:
            if nested:
                self.db.execute('RELEASE ' + savepoint)
            else:
                self.db.commit()

    def _audit(self, action, entity, identifier, payload):
        self.db.execute('INSERT INTO audit_log(action,entity_type,entity_id,payload,created_at) VALUES(?,?,?,?,?)',
                        (action, entity, identifier, json_text(payload), utc_now()))

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        result = dict(row)
        for key in ('metadata', 'config', 'mapping', 'raw_value', 'evidence'):
            if key in result:
                result[key] = json.loads(result[key])
        for key in ('enabled', 'authorized'):
            if key in result:
                result[key] = bool(result[key])
        if 'phenomenon' in result:
            result['evidence'] = result.get('metadata', {}).get('evidence', [])
        if 'quantity' in result and 'mapping' in result:
            result['allowed_qualities'] = list(QUALITIES)
        if 'system' in result and 'asset_id' in result:
            result['external_system'] = result['system']
            result['external_asset_id'] = result['asset_id']
        return result

    def _one(self, table, identifier):
        row = self.db.execute(f'SELECT * FROM {table} WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise KeyError(identifier)
        return self._decode(row)

    def devices(self):
        return [self._decode(r) for r in self.db.execute('SELECT * FROM monitoring_devices ORDER BY code,id')]

    def device(self, identifier):
        return self._one('monitoring_devices', identifier)

    def resolve_device(self, identifier):
        matches = [d for d in self.devices() if d['id'] == identifier or d['code'] == identifier]
        if len(matches) != 1:
            raise ValueError('设备 ID 或编号不存在或不唯一')
        return matches[0]

    def save_device(self, body):
        if not isinstance(body, dict):
            raise ValueError('设备格式无效')
        identifier = required_text(body.get('id') or 'MON-' + uuid4().hex[:12], '设备 ID', maximum=200)
        existing = self.db.execute('SELECT * FROM monitoring_devices WHERE id=?', (identifier,)).fetchone()
        incoming = dict(self._decode(existing) or {}, **body)
        values = [required_text(incoming.get('code') or identifier, '设备编号', maximum=200), required_text(incoming.get('name', ''), '设备名称', maximum=200)]
        values += [required_text(incoming.get(k, ''), k, False, 500) for k in ('location', 'manufacturer', 'model', 'firmware')]
        metadata = incoming.get('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata 必须是对象')
        reject_secrets(metadata)
        enabled = boolean(incoming.get('enabled', True), 'enabled')
        stamp = utc_now()
        with self.transaction():
            try:
                self.db.execute('''INSERT INTO monitoring_devices(id,code,name,location,manufacturer,model,firmware,metadata,created_at,updated_at,enabled) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET code=excluded.code,name=excluded.name,location=excluded.location,
                    manufacturer=excluded.manufacturer,model=excluded.model,firmware=excluded.firmware,metadata=excluded.metadata,updated_at=excluded.updated_at,enabled=excluded.enabled''',
                    (identifier, *values, json_text(metadata), incoming.get('created_at', stamp), stamp, enabled))
            except sqlite3.IntegrityError as exc:
                raise ValueError('设备编号已存在') from exc
            self._audit('save', 'device', identifier, incoming)
        return self.device(identifier)

    def sources(self, device_id=''):
        sql, args = ('SELECT * FROM data_sources WHERE device_id=? ORDER BY id', (device_id,)) if device_id else ('SELECT * FROM data_sources ORDER BY id', ())
        return [self._decode(r) for r in self.db.execute(sql, args)]

    def source(self, identifier):
        return self._one('data_sources', identifier)

    def save_source(self, body):
        if not isinstance(body, dict):
            raise ValueError('来源格式无效')
        identifier = required_text(body.get('id') or 'SRC-' + uuid4().hex[:12], '来源 ID', maximum=200)
        old = self.db.execute('SELECT * FROM data_sources WHERE id=?', (identifier,)).fetchone()
        incoming = dict(self._decode(old) or {}, **body)
        device_id = required_text(incoming.get('device_id', ''), '设备 ID')
        self.device(device_id)
        if old and old['device_id'] != device_id:
            if self.db.execute('SELECT 1 FROM measurement_points WHERE source_id=?', (identifier,)).fetchone() or self.db.execute('SELECT 1 FROM readings WHERE source_id=?', (identifier,)).fetchone():
                raise ValueError('已有测点或历史的来源不能移到另一设备')
        driver = required_text(incoming.get('driver_id', ''), '驱动 ID', maximum=100)
        config = incoming.get('config', {})
        if not isinstance(config, dict):
            raise ValueError('连接配置必须是对象')
        protected = json.loads(old['config']).get('offline_engineering') if old else False
        if old and json.loads(old['config']).get('honeywell_h2') and config != json.loads(old['config']):
            raise ValueError('H2 离线证据来源配置不可改写；新通信身份需独立审核')
        if protected or config.get('offline_engineering'):
            if driver != 'csv' or incoming.get('enabled', False) or incoming.get('authorized', False) or not config.get('offline_engineering'):
                raise ValueError('离线工程配置来源禁止启用采集、改为通信驱动或移除隔离标记')
        lab_protected = json.loads(old['config']).get('v03_lab_runtime') if old else False
        if lab_protected or config.get('v03_lab_runtime'):
            from .drivers.opc_ua import local_endpoint
            local_endpoint(config.get('endpoint'))
            if (driver != 'opc_ua' or incoming.get('enabled', False) or config.get('simulation') is not True
                    or config.get('laboratory_owned') is not True or config.get('v03_lab_runtime') is not True
                    or config.get('security_policy') != 'Basic256Sha256' or config.get('security_mode') != 'SignAndEncrypt'):
                raise ValueError('v0.3来源只允许受控本机测试采集器，禁止全局采集或生产连接')
            if old and config != json.loads(old['config']):
                raise ValueError('受控实验来源配置不可通过通用编辑接口改写')
        honeywell_protected = json.loads(old['config']).get('honeywell_lab_runtime') if old else False
        if honeywell_protected or config.get('honeywell_lab_runtime') or driver == 'honeywell_sim':
            from .honeywell.monitor import CONFIG
            from .honeywell.runtime import isolated_path
            isolated_path(self.path)
            if driver != 'honeywell_sim' or config != CONFIG or incoming.get('enabled', False):
                raise ValueError('Honeywell 模拟来源仅允许独立实验采集器；禁止网络参数、全局采集和移除模拟标记')
        reject_secrets(config)
        enabled = boolean(incoming.get('enabled', False), 'enabled')
        authorized = boolean(incoming.get('authorized', False), 'authorized')
        if enabled and not authorized:
            raise ValueError('启用采集前必须确认授权')
        interval, timeout = incoming.get('interval_seconds', 60), incoming.get('timeout_seconds', 5)
        for value, label in ((interval, '采集间隔'), (timeout, '超时')):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 86400:
                raise ValueError(label + '必须为有限正数，且不超过 86400 秒')
        stamp = utc_now()
        with self.transaction():
            self.db.execute('''INSERT INTO data_sources VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                device_id=excluded.device_id,driver_id=excluded.driver_id,config=excluded.config,enabled=excluded.enabled,
                authorized=excluded.authorized,interval_seconds=excluded.interval_seconds,timeout_seconds=excluded.timeout_seconds,updated_at=excluded.updated_at''',
                (identifier, device_id, driver, json_text(config), enabled, authorized, interval, timeout, incoming.get('created_at', stamp), stamp))
            self._audit('save', 'source', identifier, incoming)
        return self.source(identifier)

    def points(self, device_id=''):
        sql, args = ('SELECT * FROM measurement_points WHERE device_id=? ORDER BY name,id', (device_id,)) if device_id else ('SELECT * FROM measurement_points ORDER BY device_id,name,id', ())
        return [self._decode(r) for r in self.db.execute(sql, args)]

    def point(self, identifier):
        return self._one('measurement_points', identifier)

    def save_point(self, body):
        if not isinstance(body, dict):
            raise ValueError('测点格式无效')
        identifier = required_text(body.get('id') or 'PT-' + uuid4().hex[:16], '测点 ID', maximum=200)
        old = self.db.execute('SELECT * FROM measurement_points WHERE id=?', (identifier,)).fetchone()
        incoming = dict(self._decode(old) or {}, **body)
        device_id = required_text(incoming.get('device_id', ''), '设备 ID')
        self.device(device_id)
        source_id = incoming.get('source_id') or None
        if source_id and self.source(source_id)['device_id'] != device_id:
            raise ValueError('测点与数据源必须属于同一设备')
        name = required_text(incoming.get('name', ''), '测点名称', maximum=200)
        quantity = required_text(incoming.get('quantity', 'unknown'), '物理量', maximum=100)
        mapping = incoming.get('mapping', {})
        if not isinstance(mapping, dict):
            raise ValueError('映射必须是对象')
        unit = required_text(incoming.get('unit') or '', '单位', required=quantity != 'unknown', maximum=50)
        reject_secrets(mapping)
        semantic_status = mapping.get('semantic_status', 'UNVERIFIED')
        if semantic_status not in ('UNVERIFIED', 'REVIEWED', 'VERIFIED'):
            raise ValueError('测点语义状态无效')
        previous_mapping = json.loads(old['mapping']) if old else {}
        if old and previous_mapping.get('honeywell_h2'):
            if (mapping != previous_mapping or source_id != old['source_id'] or name != old['name'] or
                    incoming.get('mapping_version', old['mapping_version']) != old['mapping_version'] or
                    quantity != old['quantity'] or unit != old['unit'] or incoming.get('enabled', False)):
                raise ValueError('H2 离线原始点定义不可通过通用编辑替换；请保留证据并审核新版本')
        if old and old['source_id'] and self.source(old['source_id'])['config'].get('honeywell_lab_runtime'):
            if (source_id != old['source_id'] or mapping != previous_mapping or
                    incoming.get('mapping_version', 1) != old['mapping_version'] or
                    quantity != old['quantity'] or unit != old['unit'] or incoming.get('enabled', True)):
                raise ValueError('实验测点身份及映射不可通过通用编辑改写；新现场身份需独立审核建档')
        semantic_fields = lambda value: {k: v for k, v in value.items() if k.startswith('semantic_')}
        if semantic_status != 'UNVERIFIED' and not old:
            raise ValueError('请通过语义审核接口提供审核人及证据')
        if old and semantic_fields(mapping) != semantic_fields(previous_mapping):
            raise ValueError('语义状态与证据只能通过语义审核接口修改')
        if old and semantic_status != 'UNVERIFIED' and (mapping != previous_mapping or
                source_id != old['source_id'] or quantity != old['quantity'] or unit != old['unit']):
            raise ValueError('已审核映射变更前请先撤销语义确认，并重新核对')
        encoded = json_text(mapping)
        version = incoming.get('mapping_version', 1)
        if type(version) is not int or version < 1:
            raise ValueError('映射版本必须为正整数')
        enabled = boolean(incoming.get('enabled', True), 'enabled')
        if old:
            if old['device_id'] != device_id:
                raise ValueError('测点所属设备不可变')
            if old['unit'] != unit and self.db.execute('SELECT 1 FROM readings WHERE point_id=?', (identifier,)).fetchone():
                raise ValueError('已有历史的测点单位不可修改')
        prior = self.db.execute('SELECT mapping,source_id FROM point_mappings WHERE point_id=? AND version=?', (identifier, version)).fetchone()
        if prior and (prior['mapping'] != encoded or prior['source_id'] != source_id):
            raise ValueError('已有映射版本不可修改；请递增 mapping_version')
        if old and version < old['mapping_version']:
            raise ValueError('映射版本不能回退')
        stamp = utc_now()
        with self.transaction():
            try:
                self.db.execute('''INSERT INTO measurement_points VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,quantity=excluded.quantity,unit=excluded.unit,source_id=excluded.source_id,mapping=excluded.mapping,
                    mapping_version=excluded.mapping_version,enabled=excluded.enabled,updated_at=excluded.updated_at''',
                    (identifier, device_id, name, quantity, unit, source_id, encoded, version, enabled, incoming.get('created_at', stamp), stamp))
                self.db.execute('INSERT OR IGNORE INTO point_mappings VALUES(?,?,?,?,?)', (identifier, version, source_id, encoded, stamp))
                if self.db.execute('SELECT 1 FROM point_semantics WHERE point_id=?', (identifier,)).fetchone():
                    from .semantics import Semantics
                    Semantics(self).record(self.point(identifier))
            except sqlite3.IntegrityError as exc:
                raise ValueError('同一设备测点名称已存在') from exc
            self._audit('save', 'point', identifier, incoming)
        return self.point(identifier)

    def _reading(self, row):
        if not isinstance(row, dict):
            raise ValueError('采样格式无效')
        point = self.point(required_text(row.get('point_id', ''), '测点 ID'))
        device_id = required_text(row.get('device_id', ''), '设备 ID')
        if point['device_id'] != device_id:
            raise ValueError('采样设备与测点不一致')
        source_id = required_text(row.get('source_id', ''), '来源 ID')
        source = self.source(source_id)
        if source['config'].get('honeywell_h2'):
            raise ValueError('H2 工程资产没有通信授权，禁止附加实时或模拟采样')
        if source['device_id'] != device_id:
            raise ValueError('采样来源与设备不一致')
        version = row.get('mapping_version', point['mapping_version'])
        if type(version) is not int or version < 1:
            raise ValueError('映射版本必须为正整数')
        mapping = self.db.execute('SELECT source_id,mapping FROM point_mappings WHERE point_id=? AND version=?', (point['id'], version)).fetchone()
        if mapping is None or (mapping['source_id'] and mapping['source_id'] != source_id):
            raise ValueError('采样映射版本或来源不匹配')
        quality = row.get('quality', 'good')
        if quality not in QUALITIES:
            raise ValueError('数据质量状态无效')
        value = row.get('value')
        if value is None:
            if quality not in ('bad', 'uncertain', 'stale'):
                raise ValueError('缺失值仅可标记 bad、uncertain 或 stale')
        elif type(value) not in (int, float, bool) or not math.isfinite(value):
            raise ValueError('数值必须有限')
        # Explicit human semantics are versioned; an old-version record must
        # retain its original unit, even after the current unit was reviewed.
        semantic = self.db.execute('SELECT unit FROM point_semantics WHERE point_id=? AND version=?', (point['id'], version)).fetchone()
        expected_unit = semantic['unit'] if semantic else point['unit']
        unit = required_text(row.get('unit', expected_unit) or '', '单位', required=bool(expected_unit), maximum=50)
        if unit != expected_unit:
            raise ValueError('采样单位与测点单位不一致')
        return {'id': required_text(row.get('id') or 'RD-' + uuid4().hex, '采样 ID'), 'device_id': device_id,
                'point_id': point['id'], 'value': value, 'unit': unit, 'raw_value': row.get('raw_value', value), 'quality': quality,
                'source_type': required_text(row.get('source_type', source['driver_id']), '来源类型', maximum=100),
                'observed_at': normalize_time(row.get('observed_at')), 'ingested_at': normalize_time(row.get('ingested_at', utc_now())),
                'mapping_version': version, 'source_id': source_id,
                'idempotency_key': required_text(row.get('idempotency_key', ''), '幂等键', maximum=1000)}

    def insert_readings(self, rows):
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ValueError('采样列表无效或过大')
        imported = skipped = 0
        with self.transaction():
            for incoming in rows:
                record = self._reading(incoming)
                json_text(record['raw_value'])
                previous = self.db.execute('SELECT * FROM readings WHERE source_id=? AND idempotency_key=?', (record['source_id'], record['idempotency_key'])).fetchone()
                if previous:
                    previous = self._decode(previous)
                    fields = ('device_id', 'point_id', 'value', 'unit', 'raw_value', 'quality', 'source_type', 'observed_at', 'mapping_version')
                    if any(previous[k] != record[k] for k in fields):
                        raise ValueError('同一幂等键对应不同记录，整批未写入')
                    metadata = self.db.execute('SELECT * FROM reading_metadata WHERE reading_id=?', (previous['id'],)).fetchone()
                    if metadata:
                        for field in ('raw_type', 'source_timestamp', 'error'):
                            if field not in incoming:
                                continue
                            supplied = incoming[field]
                            if field == 'source_timestamp':
                                supplied = normalize_time(supplied) if supplied is not None else None
                            else:
                                supplied = str(supplied)[:4000] if field == 'error' else str(supplied)
                            if supplied != metadata[field]:
                                raise ValueError('同一幂等键对应不同来源元数据，整批未写入')
                    skipped += 1
                    continue
                columns = tuple(record)
                values = tuple(json_text(record[k]) if k == 'raw_value' else record[k] for k in columns)
                try:
                    self.db.execute('INSERT INTO readings(' + ','.join(columns) + ') VALUES(' + ','.join('?' for _ in columns) + ')', values)
                except sqlite3.IntegrityError as exc:
                    raise ValueError('采样 ID 或关联无效') from exc
                imported += 1
                point = self.point(record['point_id'])
                mapping_row = self.db.execute('SELECT mapping FROM point_mappings WHERE point_id=? AND version=?', (record['point_id'], record['mapping_version'])).fetchone()
                mapping_data = json.loads(mapping_row['mapping'])
                source = self.source(record['source_id'])
                origin = 'SIMULATED' if source['config'].get('simulation') is True else ('IMPORTED' if source['driver_id'] == 'csv' else 'UNVERIFIED')
                source_time = incoming.get('source_timestamp')
                if source_time is not None:
                    source_time = normalize_time(source_time)
                status = mapping_data.get('semantic_status', 'UNVERIFIED')
                if status not in ('UNVERIFIED', 'REVIEWED', 'VERIFIED'):
                    raise ValueError('语义状态无效')
                self.db.execute('INSERT INTO reading_metadata VALUES(?,?,?,?,?,?,?,?)',
                    (record['id'], str(incoming.get('raw_type', mapping_data.get('raw_type', 'unknown'))), source_time,
                     origin, status, mapping_data.get('semantic_key'), str(mapping_data.get('native_tag', '')),
                     str(incoming.get('error', ''))[:4000]))
            cap = self.db.execute('SELECT max_readings FROM ecm_limits WHERE singleton=1').fetchone()[0]
            total = self.db.execute('SELECT COUNT(*) FROM readings').fetchone()[0]
            if total > cap:
                raise ValueError(f'测量历史达到容量上限 {cap} 条；整批未写入，请先归档备份并调整容量设置')
            if imported:
                self._audit('insert', 'readings', '', {'imported': imported, 'skipped': skipped})
        return {'imported': imported, 'skipped': skipped}

    def set_limits(self, max_readings=100000):
        if type(max_readings) is not int or max_readings < 1:
            raise ValueError('max_readings 必须为正整数')
        # Lowering a limit does not delete history or prevent read-only service startup.
        # Subsequent inserts still enforce the configured cap atomically.
        with self.transaction():
            self.db.execute('UPDATE ecm_limits SET max_readings=? WHERE singleton=1', (max_readings,))
        return {'max_readings': max_readings}

    def latest(self, point_id):
        self.point(point_id)
        return self._decode(self.db.execute('SELECT * FROM readings WHERE point_id=? ORDER BY observed_at DESC,ingested_at DESC,id DESC LIMIT 1', (point_id,)).fetchone())

    def readings(self, point_id, start=None, end=None, quality=None, limit=500, offset=0, downsample=None):
        self.point(point_id)
        try:
            limit, offset = int(limit), int(offset)
        except (TypeError, ValueError):
            raise ValueError('分页参数无效') from None
        if not 1 <= limit <= 10000 or offset < 0:
            raise ValueError('分页参数范围无效')
        clauses, args = ['point_id=?'], [point_id]
        if start:
            start = normalize_time(start)
            clauses.append('observed_at>=?'); args.append(start)
        if end:
            end = normalize_time(end)
            clauses.append('observed_at<=?'); args.append(end)
        if start and end and start > end:
            raise ValueError('开始时间晚于结束时间')
        if quality:
            if quality not in QUALITIES:
                raise ValueError('数据质量状态无效')
            clauses.append('quality=?'); args.append(quality)
        where = ' AND '.join(clauses)
        total = self.db.execute('SELECT COUNT(*) FROM readings WHERE ' + where, args).fetchone()[0]
        if downsample is None or downsample == '':
            rows = self.db.execute('SELECT * FROM readings WHERE ' + where + ' ORDER BY observed_at,id LIMIT ? OFFSET ?', (*args, limit, offset)).fetchall()
        else:
            try:
                target = int(downsample)
            except (TypeError, ValueError):
                raise ValueError('降采样需为目标点数') from None
            if not 2 <= target <= 10000:
                raise ValueError('降采样点数范围为 2–10000')
            # Select by rank inside SQLite, preserving the first/last sample without loading all history.
            count = min(target, total)
            indexes = sorted({round(i * (total - 1) / (count - 1)) for i in range(count)}) if count > 1 else ([0] if count else [])
            indexes = indexes[offset:offset + limit]
            if indexes:
                rows = self.db.execute('WITH ranked AS (SELECT *,ROW_NUMBER() OVER(ORDER BY observed_at,id)-1 AS sample_rank FROM readings WHERE ' + where + ') SELECT * FROM ranked WHERE sample_rank IN(' + ','.join('?' for _ in indexes) + ') ORDER BY sample_rank', (*args, *indexes)).fetchall()
            else:
                rows = []
        items = [self._decode(r) for r in rows]
        for item in items:
            item.pop('sample_rank', None)
        return {'items': items, 'total': total, 'limit': limit, 'offset': offset}

    def profiles(self):
        return [dict(json.loads(row['payload']), created_at=row['created_at']) for row in self.db.execute('SELECT * FROM device_profiles ORDER BY id,version')]

    def save_profile(self, body):
        if not isinstance(body, dict):
            raise ValueError('配置包必须为对象')
        payload = dict(body)
        payload.pop('created_at', None)
        if payload.get('id') and payload.get('profile_id') and payload['id'] != payload['profile_id']:
            raise ValueError('配置包 ID 不一致')
        payload['id'] = required_text(payload.get('id', payload.get('profile_id', '')), '配置包 ID', maximum=200)
        payload.setdefault('profile_id', payload['id'])
        payload.setdefault('version', 1)
        payload.setdefault('schema_version', 1)
        payload.setdefault('verification_status', payload.pop('validation_status', 'draft'))
        if type(payload['version']) is not int or payload['version'] < 1 or payload['schema_version'] not in (1, '1.0'):
            raise ValueError('配置包版本或 schema_version 无效')
        driver = required_text(payload.get('driver_id', ''), '驱动 ID', maximum=100)
        if payload['verification_status'] not in ('draft', 'tested', 'verified') or not isinstance(payload.get('points'), list):
            raise ValueError('配置包测点或验证状态无效')
        reject_secrets(payload)
        from .drivers.profiles import validate_profile
        validate_profile(payload)
        encoded = json_text(payload)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        with self.transaction():
            old = self.db.execute('SELECT * FROM device_profiles WHERE id=? AND version=?', (payload['id'], payload['version'])).fetchone()
            if old:
                if old['payload_hash'] != digest:
                    raise ValueError('配置包版本不可变；请创建新版本')
                return dict(json.loads(old['payload']), created_at=old['created_at'])
            highest = self.db.execute('SELECT MAX(version) FROM device_profiles WHERE id=?', (payload['id'],)).fetchone()[0]
            if highest is not None and payload['version'] <= highest:
                raise ValueError('新配置包版本必须递增')
            stamp = utc_now()
            self.db.execute('INSERT INTO device_profiles VALUES(?,?,?,?,?,?,?,?)', (payload['id'], payload['version'], 1, driver, payload['verification_status'], encoded, digest, stamp))
            self._audit('save', 'profile', payload['id'], {'version': payload['version'], 'hash': digest})
        return dict(payload, created_at=stamp)

    def observations(self, device_id=''):
        sql, args = ('SELECT * FROM observations WHERE device_id=? ORDER BY observed_at DESC,id', (device_id,)) if device_id else ('SELECT * FROM observations ORDER BY observed_at DESC,id', ())
        return [self._decode(r) for r in self.db.execute(sql, args)]

    def save_observation(self, body):
        if not isinstance(body, dict):
            raise ValueError('观察记录格式无效')
        identifier = required_text(body.get('id') or 'OBS-' + uuid4().hex, '观察 ID')
        if self.db.execute('SELECT 1 FROM observations WHERE id=?', (identifier,)).fetchone():
            raise ValueError('观察记录 ID 已存在')
        device_id = required_text(body.get('device_id', ''), '设备 ID')
        self.device(device_id)
        phenomenon = required_text(body.get('phenomenon', ''), '观察现象')
        hypothesis = required_text(body.get('hypothesis', ''), '怀疑原因', False)
        conclusion = required_text(body.get('conclusion', ''), '结论', False)
        status = body.get('status', 'pending')
        if status not in ('pending', 'resolved') or (status == 'resolved' and not conclusion):
            raise ValueError('已解决观察需有验证结论')
        stamp = utc_now()
        observed = normalize_time(body.get('observed_at', body.get('created_at', stamp)))
        created = normalize_time(body.get('created_at', stamp))
        resolved = normalize_time(body.get('resolved_at', stamp)) if status == 'resolved' else None
        metadata = body.get('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata 必须是对象')
        with self.transaction():
            if 'evidence' in body:
                metadata = dict(metadata, evidence=body['evidence'])
            self.db.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?)', (identifier, device_id, phenomenon, hypothesis, conclusion, status, observed, created, resolved, json_text(metadata)))
            self._audit('save', 'observation', identifier, body)
        return self._one('observations', identifier)

    def resolve_observation(self, identifier, body):
        original = self._one('observations', identifier)
        conclusion = required_text(body.get('conclusion', ''), '验证结论')
        evidence = body.get('evidence', [])
        if not isinstance(evidence, (list, dict, str)):
            raise ValueError('证据格式无效')
        stamp = normalize_time(body.get('verified_at', utc_now()))
        with self.transaction():
            metadata = dict(original['metadata'], evidence=evidence)
            self.db.execute("UPDATE observations SET conclusion=?,status='resolved',resolved_at=?,metadata=? WHERE id=?", (conclusion, stamp, json_text(metadata), identifier))
            self.db.execute('INSERT INTO validation_records VALUES(?,?,?,?,?,?,?,?,?,?)', ('VAL-' + uuid4().hex, identifier, original['device_id'], None, None, None, json_text(evidence), conclusion, stamp, utc_now()))
            self._audit('resolve', 'observation', identifier, body)
        return self._one('observations', identifier)

    def link_asset(self, body):
        system = required_text(body.get('system', body.get('external_system', 'maintenance_workbench')), '外部系统', maximum=100)
        asset_id = required_text(body.get('asset_id', body.get('external_asset_id', '')), '稳定资产 ID', maximum=200)
        device_id = required_text(body.get('device_id', ''), '设备 ID')
        self.device(device_id)
        metadata = body.get('metadata', {})
        if not isinstance(metadata, dict):
            raise ValueError('metadata 必须为对象')
        with self.transaction():
            old = self.db.execute('SELECT device_id FROM external_asset_links WHERE system=? AND asset_id=?', (system, asset_id)).fetchone()
            if old and old['device_id'] != device_id:
                raise ValueError('此稳定资产 ID 已关联另一监测设备')
            self.db.execute('INSERT OR IGNORE INTO external_asset_links VALUES(?,?,?,?,?)', (system, asset_id, device_id, json_text(metadata), utc_now()))
            self._audit('link', 'external_asset', asset_id, body)
        return self._decode(self.db.execute('SELECT * FROM external_asset_links WHERE system=? AND asset_id=?', (system, asset_id)).fetchone())

    def summary(self):
        result = {}
        for key, table in (('devices', 'monitoring_devices'), ('points', 'measurement_points'), ('sources', 'data_sources'), ('readings', 'readings'), ('observations', 'observations'), ('profiles', 'device_profiles'), ('asset_links', 'external_asset_links')):
            result[key] = self.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
        result['pending_observations'] = self.db.execute("SELECT COUNT(*) FROM observations WHERE status='pending'").fetchone()[0]
        result['latest_observed_at'] = self.db.execute('SELECT MAX(observed_at) FROM readings').fetchone()[0]
        result['last_observed_at'] = result['latest_observed_at']
        result['observations_open'] = result['pending_observations']
        result['sources_enabled'] = self.db.execute('SELECT COUNT(*) FROM data_sources WHERE enabled=1').fetchone()[0]
        result['quality_counts'] = {quality: self.db.execute('SELECT COUNT(*) FROM readings WHERE quality=?', (quality,)).fetchone()[0] for quality in QUALITIES}
        result['errors'] = 0
        result['max_readings'] = self.db.execute('SELECT max_readings FROM ecm_limits WHERE singleton=1').fetchone()[0]
        return result

    def asset_links(self):
        return [self._decode(r) for r in self.db.execute('SELECT * FROM external_asset_links ORDER BY system,asset_id')]

    def integrity(self):
        check = [r[0] for r in self.db.execute('PRAGMA integrity_check')]
        refs = [dict(r) for r in self.db.execute('PRAGMA foreign_key_check')]
        return {'ok': check == ['ok'] and not refs, 'integrity_check': check, 'foreign_key_errors': refs}

    def backup(self, path):
        destination = canonical_path(path)
        if destination == self.path or self.db.in_transaction:
            raise ValueError('备份目标不能为源库，且不能在活动事务中备份')
        if destination.exists():
            raise ValueError('备份目标已存在')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(destination)) as target, target:
            self.db.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or target.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('备份校验失败')
        return {'path': str(destination), 'integrity': 'ok', 'bytes': destination.stat().st_size}
