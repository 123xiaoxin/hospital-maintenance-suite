"""Versioned loopback HTTP API. External applications use read-only routes."""
import argparse
import csv
import io
import json
import logging
import mimetypes
import secrets
import sqlite3
import tempfile
import threading
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__
from .collector import Collector
from .imports import Imports
from .storage import Store
from .drivers.profiles import validate_profile
from .drivers.base import DriverError
from .discovery.engine import Engine
from .honeywell.simulation import SiteRuntime
from . import v02_api
from . import multivendor_api
from . import wincc_engineering_api
from .opc import api as opc_lab_api
from .honeywell import api as honeywell_lab_api
from .honeywell import engineering_api as honeywell_engineering_api
from .topology import Topology
from .semantics import point_contract, reading_contract
from .multivendor.importers import ImportValidationError

ROOT = Path(__file__).resolve().parents[1]
LOG = logging.getLogger('ecm.api')


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address=('127.0.0.1', 8767), db_path=None, config=None):
        if address[0] != '127.0.0.1':
            raise ValueError('ECM 仅支持本机回环地址；远程部署需要独立认证配置')
        self.db_path = Path(db_path or ROOT/'data'/'ecm.sqlite3').resolve()
        if config and (config.get('honeywell_lab') or config.get('honeywell_engineering')):
            from .honeywell.runtime import isolated_path
            isolated_path(self.db_path)
        if config and config.get('v03_opc') and (self.db_path.is_relative_to(ROOT/'data') or
                self.db_path.is_relative_to(ROOT/'artifacts/wincc-engineering-20261014')):
            raise ValueError('OPC lab refuses formal/phase-three database before any migration')
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        store = Store(self.db_path)
        if config and 'max_readings' in config:
            store.set_limits(config['max_readings'])
        store.close()
        self.config = config or {}
        self.token = secrets.token_urlsafe(32)
        self.wincc_previews = {}
        self.wincc_preview_lock = threading.Lock()
        honeywell_engineering_api.initialize(self)
        self.collector = Collector(self.db_path)
        self.discovery = Engine()
        self.simulation = SiteRuntime(self.db_path)
        self.opc_runtime = None
        self.honeywell_runtime = None
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS ecm_driver_states(id TEXT PRIMARY KEY,enabled INTEGER NOT NULL,reason TEXT NOT NULL)')
            for driver_id, enabled, reason in db.execute('SELECT * FROM ecm_driver_states'):
                if not enabled:
                    self.collector.registry.disable(driver_id, reason)
        super().__init__(address, Handler)
        if config and config.get('honeywell_lab'):
            from .honeywell.runtime import HoneywellRuntime
            settings = config['honeywell_lab']
            try:
                self.honeywell_runtime = HoneywellRuntime(self.db_path,
                    period=settings.get('period', 1), stale_seconds=settings.get('stale_seconds', 5))
            except BaseException:
                super().server_close()
                raise
        if config and config.get('v03_opc'):
            from .opc.runtime import LabRuntime
            settings=config['v03_opc']
            try:
                self.opc_runtime=LabRuntime(self.db_path,settings['directory'],
                    opc_port=settings.get('port',0),period=settings.get('period',1),
                    stale_seconds=settings.get('stale_seconds',5))
            except BaseException:
                if self.honeywell_runtime:
                    self.honeywell_runtime.close()
                super().server_close()
                raise

    def shutdown(self):
        self.collector.stop()
        super().shutdown()

    def server_close(self):
        self.collector.stop()
        if self.opc_runtime:
            self.opc_runtime.close()
        if self.honeywell_runtime:
            self.honeywell_runtime.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt, *_args):
        # Do not record URLs, device addresses, payloads or tokens.
        LOG.debug('HTTP request completed')

    def send(self, status, body, content_type='application/json; charset=utf-8', filename=None):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if filename:
            self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(raw)

    def error(self, status, code, message):
        self.send(status, {'error': {'code': code, 'message': message}, 'message': message})

    def safe_origin(self):
        host = f'127.0.0.1:{self.server.server_port}'
        if self.headers.get('Host') != host or self.headers.get('Origin') not in (None, 'http://'+host):
            self.error(403, 'origin_denied', '请通过本机 127.0.0.1 地址访问')
            return False
        if self.headers.get('Sec-Fetch-Site') not in (None, 'same-origin', 'none'):
            self.error(403, 'origin_denied', '请求来源不允许')
            return False
        return True

    def do_GET(self):
        if not self.safe_origin():
            return
        url = urlsplit(self.path)
        path = unquote(url.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        store = None
        try:
            if path in ('/', '/index.html', '/app.js', '/v02.js', '/wincc.js', '/opc-live.js', '/honeywell-live.js', '/honeywell-engineering.js', '/style.css', '/favicon.svg'):
                file = ROOT/'ecm'/'web'/('index.html' if path == '/' else path[1:])
                self.send(200, file.read_bytes(), (mimetypes.guess_type(file.name)[0] or 'text/plain')+'; charset=utf-8')
                return
            if path == '/favicon.ico':
                self.send(204, b'', 'image/x-icon')
                return
            if path == '/api/v1/health':
                with closing(sqlite3.connect(self.server.db_path)) as db:
                    db.execute('SELECT 1').fetchone()
                self.send(200, {'application': 'equipment-condition-manager', 'version': __version__,
                               'edition': 'multivendor', 'schema_version': 3, 'api_version': 'v1', 'ok': True})
                return
            if path == '/api/v1/session':
                self.send(200, {'token': self.server.token})
                return
            if path == '/api/v1/collector/status':
                self.send(200, self.server.collector.status())
                return
            if path == '/api/v1/drivers':
                self.send(200, {'items': self.server.collector.registry.list()})
                return
            if opc_lab_api.get(self,path,query):
                return
            if honeywell_lab_api.get(self,path,query):
                return
            if honeywell_engineering_api.get(self,path,query):
                return
            store = Store(self.server.db_path)
            parts = path.strip('/').split('/')
            if wincc_engineering_api.get(self, path, query, store) or multivendor_api.get(self, path, query, store) or v02_api.get(self, path, query, store):
                return
            if path == '/api/v1/summary':
                result = store.summary()
                result['errors'] = sum(r['status'] == 'failed' for r in self.server.collector.status()['runs'])
                result['topology'] = Topology(store).summarize()
                self.send(200, result)
            elif path == '/api/v1/devices':
                self.send(200, {'items': store.devices()})
            elif len(parts) == 4 and parts[:3] == ['api', 'v1', 'devices']:
                self.send(200, store.device(parts[3]))
            elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'devices'] and parts[4] == 'points':
                store.device(parts[3])
                self.send(200, {'items': [point_contract(p) for p in store.points(parts[3])]})
            elif path == '/api/v1/points':
                self.send(200, {'items': [point_contract(p) for p in store.points(query.get('device_id', ''))]})
            elif path == '/api/v1/points/latest':
                identifiers = json.loads(query.get('ids', '[]'))
                if (not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 500 or
                        any(not isinstance(i, str) or len(i) > 200 for i in identifiers) or
                        len(set(identifiers)) != len(identifiers)):
                    raise ValueError('最新值批量查询需要 1..500 个不同测点 ID')
                items = []
                for identifier in identifiers:
                    point = store.point(identifier)
                    reading = store.latest(identifier)
                    items.append({'point_id': identifier, 'reading': self.freshness(store, point, reading) if reading else None})
                self.send(200, {'items': items})
            elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'points']:
                point = store.point(parts[3])
                if parts[4] == 'latest':
                    reading = store.latest(parts[3])
                    if reading:
                        reading = self.freshness(store, point, reading)
                    self.send(200, {'reading': reading})
                elif parts[4] in ('readings', 'export'):
                    if parts[4] == 'export':
                        store.db.execute('BEGIN')
                    result = store.readings(parts[3], start=query.get('start'), end=query.get('end'), quality=query.get('quality'),
                                            limit=10000 if parts[4] == 'export' else int(query.get('limit', 500)),
                                            offset=0 if parts[4] == 'export' else int(query.get('offset', 0)),
                                            downsample=int(query['downsample']) if query.get('downsample') and parts[4] != 'export' else None)
                    if parts[4] == 'readings':
                        result['items'] = [reading_contract(store, r) for r in result['items']]
                        self.send(200, result)
                    else:
                        stream = io.StringIO(newline='')
                        writer = csv.writer(stream)
                        columns = ['device_id', 'point_id', 'observed_at', 'ingested_at', 'value', 'unit', 'raw_value', 'quality', 'source_type', 'mapping_version']
                        writer.writerow(columns)
                        for row in result['items']:
                            writer.writerow([safe_cell(row.get(c, '')) for c in columns])
                        offset = len(result['items'])
                        while offset < result['total']:
                            page = store.readings(parts[3], start=query.get('start'), end=query.get('end'), quality=query.get('quality'), limit=10000, offset=offset)
                            for row in page['items']:
                                writer.writerow([safe_cell(row.get(c, '')) for c in columns])
                            if not page['items']:
                                break
                            offset += len(page['items'])
                        self.send(200, stream.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', 'ecm-readings.csv')
                else:
                    self.error(404, 'not_found', '接口不存在')
            elif path == '/api/v1/sources':
                self.send(200, {'items': store.sources(query.get('device_id', ''))})
            elif path == '/api/v1/profiles':
                self.send(200, {'items': store.profiles()})
            elif path == '/api/v1/observations':
                self.send(200, {'items': store.observations(query.get('device_id', ''))})
            elif path == '/api/v1/asset-links':
                self.send(200, {'items': store.asset_links()})
            elif path == '/api/v1/backup':
                with tempfile.TemporaryDirectory(dir=self.server.db_path.parent) as temp:
                    file = Path(temp)/'ecm.sqlite3'
                    store.backup(file)
                    self.send(200, file.read_bytes(), 'application/octet-stream', 'ecm-backup.sqlite3')
            else:
                self.error(404, 'not_found', '接口不存在')
        except KeyError:
            self.error(404, 'not_found', '记录不存在')
        except (ValueError, TypeError) as error:
            self.error(400, 'invalid_input', str(error))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            LOG.error('API read failed (%s)', type(error).__name__)
            self.error(500, 'internal_error', '读取失败，请检查本机运行日志')
        finally:
            if store:
                store.close()

    def freshness(self, store, point, reading):
        result = reading_contract(store, reading)
        if point.get('source_id') and store.source(point['source_id'])['config'].get('honeywell_lab_runtime'):
            from .opc.persistence import current
            runtime = self.server.honeywell_runtime
            live = current(store, point['id'], runtime=runtime.status() if runtime else {'state': 'STOPPED'},
                           stale_seconds=runtime.stale_seconds if runtime else 5)
            result.update(value=live['value'], quality=live['quality'], error=live['error'],
                          data_mode='simulation', sample_origin='SIMULATED', historical_only=live['value'] is None)
            return result
        if point['mapping'].get('v03_lab_binding'):
            from .opc.persistence import current
            runtime=getattr(self.server,'opc_runtime',None)
            live=current(store,point['id'],runtime=runtime.status() if runtime else {'state':'STOPPED'})
            result.update(value=live['value'],quality=live['quality'],error=live['error'],
                          data_mode='simulation',sample_origin='SIMULATED',historical_only=live['historical_only'])
            return result
        source = store.source(reading['source_id']) if reading.get('source_id') else None
        result['data_mode'] = 'unverified' if not source else ('simulation' if source['config'].get('simulation') is True else ('offline' if source['driver_id']=='csv' else 'online'))
        if source and source['driver_id'] != 'csv':
            age = (datetime.now(timezone.utc)-datetime.fromisoformat(reading['observed_at'].replace('Z', '+00:00'))).total_seconds()
            stale_seconds = max(float(source['interval_seconds'])*3, float(source.get('timeout_seconds', 3))*2)
            result['age_seconds'] = max(0, age)
            result['stored_quality'] = reading['quality']
            if age > stale_seconds and reading['quality'] in ('good', 'uncertain'):
                result['quality'] = 'stale'
            if source['driver_id'] == 'simulation_site' and not self.server.simulation.status(source['config'].get('site_id','honeywell-demo'))['running'] and reading['quality'] in ('good', 'uncertain'):
                result['quality'] = 'stale'
        return result

    def discard_rejected_body(self):
        # Windows may abort a socket closed with a large unread request body,
        # hiding the already-sent 403 from the client. Drain a bounded body
        # without parsing it or opening a database.
        try:
            remaining=int(self.headers.get('Content-Length','0'))
            if not 0<remaining<=20_000_000:return
            self.connection.settimeout(1)
            while remaining:
                chunk=self.rfile.read(min(65536,remaining))
                if not chunk:break
                remaining-=len(chunk)
        except (OSError,ValueError):
            pass

    def do_POST(self):
        if not self.safe_origin():
            return
        if not secrets.compare_digest(self.headers.get('X-ECM-Token', ''), self.server.token):
            self.error(403, 'read_only', '修改操作需要 ECM 本机管理会话，请刷新页面')
            self.discard_rejected_body()
            return
        store = None
        try:
            if not self.headers.get('Content-Type', '').startswith('application/json'):
                self.error(415, 'content_type', '请使用 JSON 请求')
                return
            path = unquote(urlsplit(self.path).path)
            size = int(self.headers.get('Content-Length', '0'))
            maximum = 20_000_000 if path in ('/api/v1/wincc/import/preview', '/api/v1/honeywell-engineering/import/preview') else 4_000_000
            if not 0 < size <= maximum:
                raise ValueError('请求为空或超过此接口的上传大小限制')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError('请求体必须是对象')
            path = unquote(urlsplit(self.path).path)
            parts = path.strip('/').split('/')
            if opc_lab_api.post(self,path,body):
                return
            if honeywell_lab_api.post(self,path,body):
                return
            if honeywell_engineering_api.post(self,path,body):
                return
            if path == '/api/v1/wincc/import/preview':
                self.send(200, wincc_engineering_api.preview(self.server, body))
                return
            if path.startswith('/api/v1/collector/'):
                methods = {'start': self.server.collector.start, 'stop': self.server.collector.stop,
                           'run': lambda: self.server.collector.run_once(body.get('source_id'))}
                if parts[-1] not in methods:
                    self.error(404, 'not_found', '采集操作不存在')
                    return
                self.send(200, methods[parts[-1]]())
                return
            if path == '/api/v1/shutdown':
                self.send(200, {'ok': True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            store = Store(self.server.db_path)
            if wincc_engineering_api.post(self, path, body, store) or multivendor_api.post(self, path, body, store) or v02_api.post(self, path, body, store):
                return
            methods = {'/api/v1/devices': store.save_device, '/api/v1/points': store.save_point,
                       '/api/v1/observations': store.save_observation, '/api/v1/asset-links': store.link_asset}
            if path in methods:
                result = methods[path](body)
            elif path == '/api/v1/sources':
                if body.get('driver_id') not in {d['driver_id'] for d in self.server.collector.registry.list()} | {'csv'}:
                    raise ValueError('未知驱动')
                self.validate_config(body.get('config', {}))
                if body.get('enabled') and body.get('driver_id') != 'csv':
                    self.server.collector.registry.create(body['driver_id'], self.driver_config(body['driver_id'], body.get('config', {}), body.get('authorized', False)))
                result = store.save_source(body)
            elif path == '/api/v1/profiles':
                validate_profile(body)
                result = store.save_profile(body)
            elif path == '/api/v1/imports/preview':
                result = Imports(store).preview(body)
            elif path == '/api/v1/imports/commit':
                result = Imports(store).commit(body)
            elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'observations'] and parts[4] == 'resolve':
                result = store.resolve_observation(parts[3], body)
            elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'sources']:
                source = store.source(parts[3])
                if parts[4] in ('enable', 'disable'):
                    source['enabled'] = parts[4] == 'enable'
                    if 'authorized' in body:
                        source['authorized'] = body['authorized']
                    if not source['authorized'] and source['enabled']:
                        raise ValueError('请先明确授权此设备的数据采集')
                    if source['enabled'] and source['driver_id'] != 'csv':
                        self.server.collector.registry.create(source['driver_id'], self.driver_config(source['driver_id'], source['config'], True))
                    result = store.save_source(source)
                elif parts[4] == 'apply-profile':
                    result = self.apply_profile(store, source, body)
                else:
                    raise ValueError('数据源操作不存在')
            elif path == '/api/v1/retention/archive':
                result = self.archive(store, body)
            elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'drivers'] and parts[4] in ('enable', 'disable'):
                registry = self.server.collector.registry
                driver_id, enabled = parts[3], parts[4] == 'enable'
                reason = str(body.get('reason', '由管理界面停用'))[:500]
                if driver_id not in {d['driver_id'] for d in registry.list()}:
                    raise ValueError('未知驱动')
                with store.transaction():
                    store.db.execute('INSERT OR REPLACE INTO ecm_driver_states VALUES(?,?,?)', (driver_id, enabled, reason))
                    store._audit('enable' if enabled else 'disable', 'driver', driver_id, {'reason': reason})
                registry.enable(driver_id) if enabled else registry.disable(driver_id, reason)
                result = {'items': registry.list()}
            else:
                self.error(404, 'not_found', '接口不存在')
                return
            self.send(200, result)
        except KeyError:
            self.error(404, 'not_found', '记录不存在或缺少必要字段')
        except ImportValidationError as error:
            self.send(400, {'error': {'code': error.code, 'message': str(error), 'details': error.errors},
                            'errors': error.errors})
        except (ValueError, TypeError, DriverError, TimeoutError) as error:
            self.error(400, 'invalid_input', str(error))
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:
            LOG.error('API update failed (%s)', type(error).__name__)
            self.error(500, 'internal_error', '保存失败，请检查本机运行日志')
        finally:
            if store:
                store.close()

    @staticmethod
    def validate_config(config):
        if not isinstance(config, dict):
            raise ValueError('连接配置必须是对象')
        forbidden = {'password', 'secret', 'token', 'api_key', 'credentials'}
        if any(str(k).lower() in forbidden for k in config):
            raise ValueError('请勿将凭据写入配置；当前只读驱动无需账户密码')

    def driver_config(self, driver_id, config, authorized):
        result = dict(config, authorized=authorized)
        if driver_id == 'simulation_site':
            result['db_path'] = str(self.server.db_path)
        return result

    @staticmethod
    def apply_profile(store, source, body):
        profile_id = body.get('profile_id')
        version = body.get('version', 1)
        profiles = [p for p in store.profiles() if p.get('profile_id', p.get('id')) == profile_id and p['version'] == version]
        if not profiles:
            raise KeyError(profile_id)
        profile = profiles[0]
        validation_copy = {k: v for k, v in profile.items() if k != 'created_at'}
        # The Store exposes both aliases while the public schema has one canonical ID.
        validation_copy.pop('id', None)
        validate_profile(validation_copy)
        if profile['driver_id'] != source['driver_id']:
            raise ValueError('配置包驱动与数据源驱动不一致')
        with store.transaction():
            created = []
            for definition in profile['points']:
                raw_id = definition.get('id', definition.get('point_id'))
                point_id = source['device_id']+':'+str(raw_id)
                try:
                    existing = store.point(point_id)
                except KeyError:
                    existing = {}
                mapping = dict(definition.get('mapping', {}), profile_id=profile_id, profile_version=version)
                if existing and existing.get('mapping') == mapping and existing.get('source_id') == source['id']:
                    created.append(existing)
                    continue
                data = dict(existing, id=point_id, device_id=source['device_id'], source_id=source['id'],
                            name=definition['name'], quantity=definition.get('quantity') or 'unknown', unit=definition['unit'],
                            mapping=mapping, mapping_version=max(version, existing.get('mapping_version', 0)+1), enabled=True)
                created.append(store.save_point(data))
        return {'source': source, 'points': created}

    @staticmethod
    def archive(store, body):
        # Archive to an inspectable consistent database. Deletion is separately authorized.
        before = body.get('before')
        if not isinstance(before, str):
            raise ValueError('需要带时区的归档截止时间')
        parsed = datetime.fromisoformat(before.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError('归档截止时间需要时区')
        directory = ROOT/'data'/'archives'
        directory.mkdir(parents=True, exist_ok=True)
        path = directory/('ecm-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+secrets.token_hex(3)+'.sqlite3')
        store.backup(path)
        return {'archived': True, 'file': path.name, 'before': before, 'deleted': 0}


def safe_cell(value):
    text = '' if value is None else str(value)
    return "'"+text if text.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) and not isinstance(value, (int, float)) else text


def main():
    parser = argparse.ArgumentParser(description='ECM 本机独立服务')
    parser.add_argument('--port', type=int)
    parser.add_argument('--db', default=str(ROOT/'data'/'ecm.sqlite3'))
    parser.add_argument('--config', default=str(ROOT/'config'/'ecm.json'))
    args = parser.parse_args()
    config_file = Path(args.config)
    config = json.loads(config_file.read_text(encoding='utf-8-sig')) if config_file.exists() else {}
    log_dir = Path(args.db).resolve().parent
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=log_dir/'ecm.log', level=logging.INFO, encoding='utf-8',
                        format='%(asctime)s %(levelname)s %(name)s %(message)s')
    server = Server((config.get('host', '127.0.0.1'), args.port or config.get('port', 8767)), args.db, config)
    try:
        # Starting the API does not authorize or start equipment collection.
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
