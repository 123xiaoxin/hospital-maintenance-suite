"""本机工作台服务。运行 python server.py，浏览器访问 127.0.0.1:8766。"""
import argparse
from contextlib import closing
import csv
import io
import json
import mimetypes
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

from core import safe_cell, DEFAULT_MENTION_NAMES
from workbench import Workbench, Invalid, Conflict, suggest
from collector_service import Collector
import field_data
import unit_map
from inventory_import import ingest_inventory, list_reviews, resolve_review
from inventory_summary import inventory_summary
from ecm_adapter import ECMAdapter, ECMUnavailable

ROOT = Path(__file__).resolve().parent


def live_review_candidates(ecm, directory):
    entries, unavailable = directory
    if not ecm.enabled or unavailable:
        return None
    return [row for row in entries.values() if not row.get('cached')]


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db_path):
        self.db_path = Path(db_path)
        self.token = secrets.token_urlsafe(32)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ensure_backup()
        store = Workbench(self.db_path)
        legacy=ROOT.parent/'maintenance-app'/'data'/'workbench.json'
        if self.db_path.resolve()==(ROOT/'records.sqlite3').resolve() and legacy.exists() and not store.db.execute("SELECT 1 FROM capture_meta WHERE key='field_legacy_imported'").fetchone():
            field_data.migrate_legacy(store,{'revision':store.state()['revision'],'data':json.loads(legacy.read_text(encoding='utf-8-sig'))})
        store.close()
        production=self.db_path.resolve()==(ROOT/'records.sqlite3').resolve()
        config_path=ROOT/'config.json' if production else self.db_path.parent/'collector-config.json'
        if not config_path.exists():
            template = ROOT/'config.json'
            if not template.exists():
                template = ROOT/'config.example.json'
            config_path.write_bytes(template.read_bytes())
        self.collector=Collector(self.db_path,config_path=config_path,enabled=production)
        plugin_config=json.loads(config_path.read_text(encoding='utf-8-sig'))
        integration_path=(ROOT if production else self.db_path.parent)/'ecm-integration.json'
        integration={}
        integration_error=''
        if integration_path.exists():
            try:
                integration=json.loads(integration_path.read_text(encoding='utf-8-sig'))
                if not isinstance(integration,dict):
                    raise ValueError('插件配置必须是对象')
            except (OSError,ValueError) as error:
                integration={}
                integration_error='ECM 插件配置文件无效'
        plugin_enabled=os.environ.get('ECM_ENABLED',str(integration.get('enabled',plugin_config.get('ecm_enabled',False)))).lower() in ('1','true','yes')
        if integration_error and 'ECM_ENABLED' not in os.environ:
            plugin_enabled=True
        try:
            self.ecm=ECMAdapter(os.environ.get('ECM_API_URL',integration.get('url',plugin_config.get('ecm_api_url','http://127.0.0.1:8767'))),enabled=plugin_enabled)
        except ValueError as error:
            self.ecm=ECMAdapter(enabled=plugin_enabled)
            integration_error=str(error)
        self.ecm.configuration_error=integration_error
        super().__init__(address, Handler)

    def shutdown(self):
        self.collector.stop(wait=True)
        super().shutdown()

    def ensure_backup(self):
        if not self.db_path.exists():
            return
        with closing(sqlite3.connect(self.db_path)) as source:
            if source.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_state'").fetchone():
                return
            backup = self.db_path.with_name(self.db_path.stem + '-before-workbench.sqlite3')
            if not backup.exists():
                with closing(sqlite3.connect(backup)) as target:
                    source.backup(target)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send(self, code, data, content_type='application/json; charset=utf-8', filename=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if filename:
            self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def safe_host(self):
        host = f'127.0.0.1:{self.server.server_port}'
        if self.headers.get('Host') != host:
            self.send(403, {'error':'请通过本机 127.0.0.1 地址访问'})
            return False
        if self.headers.get('Origin') not in (None, 'http://'+host):
            self.send(403, {'error':'请求来源不允许'})
            return False
        return True

    def do_GET(self):
        if not self.safe_host():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        store = None
        try:
            if url.path in ('/','/app.js','/unified.js','/style.css','/integration.css','/unified.css',
                            '/unit-map.html','/unit-map.js','/unit-map.css','/unit-points.js',
                            '/unit-points.json','/unit-drawing.js','/jk35-circuit.html','/jk35-circuit.js',
                            '/jk35-circuit.css','/jk35-valve.js',
                            '/cabinet-view.js','/cabinet-view.css',
                            '/inventory.html','/inventory.js','/inventory.css'):
                path = ROOT/'web'/('index.html' if url.path == '/' else url.path[1:])
                media_type = mimetypes.guess_type(str(path))[0] or 'text/plain'
                if path.suffix not in ('.png', '.jpg'):
                    media_type += '; charset=utf-8'
                self.send(200,path.read_bytes(),media_type)
                return
            if url.path == '/favicon.ico':
                self.send(204,b'','image/x-icon')
                return
            if url.path == '/api/ecm/status':
                self.send(200,self.server.ecm.status())
                return
            if url.path == '/api/ecm/field':
                hours=int(query.get('hours',['24'])[0])
                if hours not in (0,6,24,168,720):
                    raise Invalid('时间范围无效')
                self.send(200,self.server.ecm.field(query.get('deviceId',[''])[0],query.get('point',[''])[0],hours))
                return
            if url.path.startswith('/api/ecm/'):
                self.send(200,self.server.ecm.get(url.path[len('/api/ecm'):],{k:v[0] for k,v in query.items()}))
                return
            store = Workbench(self.server.db_path)
            if url.path == '/api/health':
                self.send(200,{'application':'wechat-maintenance-workbench','ok':True,'unitMapVersion':10})
            elif url.path == '/api/inventory':
                directory = unit_map.external_directory(store,self.server.ecm,refresh_cache=True)
                with store.db:
                    store.db.execute('BEGIN')
                    result = inventory_summary(store,self.server.ecm,directory)
                    result.update(list_reviews(store,live_external=live_review_candidates(self.server.ecm,directory)))
                self.send(200,dict(result,token=self.server.token))
            elif url.path == '/api/unit-map/devices':
                self.send(200,dict(unit_map.devices(store,self.server.ecm,refresh_cache=True),token=self.server.token,pointEditVersion=2))
            elif url.path == '/api/unit-map':
                self.send(200,unit_map.points(store,self.server.ecm,query.get('deviceId',[''])[0]))
            elif url.path == '/api/state':
                config = self.server.collector.config
                last = store.db.execute('SELECT MAX(observed_at),COUNT(*) FROM messages').fetchone()
                self.send(200,dict(store.state(),token=self.server.token,collector={'groups':config['groups'],'mentionNames':config.get('mention_names',DEFAULT_MENTION_NAMES),'calibratedPosition':bool(config.get('icon_rect')),'lastCaptured':last[0],'messageCount':last[1]}))
            elif url.path == '/api/inbox':
                page = max(1,int(query.get('page',['1'])[0]))
                self.send(200,store.inbox(query.get('q',[''])[0],query.get('status',['pending'])[0],page))
            elif url.path == '/api/collector/status':
                self.send(200,self.server.collector.status())
            elif url.path == '/api/field':
                hours=int(query.get('hours',['24'])[0])
                if hours not in (0,6,24,168,720):
                    raise Invalid('时间范围无效')
                self.send(200,field_data.read_field(store,query.get('deviceId',[''])[0],query.get('point',[''])[0],hours,query.get('mode',['real'])[0]))
            elif url.path == '/api/suggest':
                raw = query.get('text',[''])[0]
                self.send(200,suggest(raw,store.state()['state']['devices']))
            elif url.path == '/api/logs':
                cursor = store.db.execute('SELECT source_key,source_path,log_date,title,content,imported_at FROM external_logs ORDER BY log_date DESC,source_key')
                keys = [c[0] for c in cursor.description]
                from openclaw_logs import source_status, ledger_rows
                rows = [dict(zip(keys,r)) for r in cursor]
                ledger = [dict(item,sourceKey=row['source_key'],sourcePath=row['source_path']) for row in rows if row['source_key'].endswith('台账-手术室维修工单.md') for item in ledger_rows(row['content'])]
                self.send(200,{'rows':rows,'orders':ledger,'source':source_status()})
            elif url.path == '/api/export.json':
                self.send(200,store.state()['state'],filename='maintenance-ledger.json')
            elif url.path == '/api/export.csv':
                state = store.state()['state']
                names = {d['id']:d['name'] for d in state['devices']}
                stream = io.StringIO(newline='')
                writer = csv.writer(stream)
                writer.writerow(['工单编号','日期','设备','地点','负责人','类型','状态','事项','过程','结果','原消息编号'])
                for row in state['orders']:
                    writer.writerow([safe_cell(v) for v in [row['id'],row['date'],names.get(row['deviceId'],'未关联'),row.get('location',''),row.get('assignee',''),row['type'],row['status'],row['fault'],row['process'],row['result'],','.join(str(s['messageId']) for s in row.get('sources',[]))]])
                self.send(200,stream.getvalue().encode('utf-8-sig'),'text/csv; charset=utf-8','maintenance-orders.csv')
            elif url.path == '/api/backup':
                # SQLite 在线备份包含 WAL 中已提交数据。
                with tempfile.TemporaryDirectory() as temp:
                    path = Path(temp)/'backup.sqlite3'
                    with closing(sqlite3.connect(path)) as destination:
                        store.db.backup(destination)
                    saved = path.read_bytes()
                self.send(200,saved,'application/octet-stream','maintenance-full-backup.sqlite3')
            else:
                self.send(404,{'error':'未找到'})
        except ECMUnavailable as error:
            self.send(503,{'error':str(error),'code':'ecm_unavailable'})
        except (Invalid, ValueError) as error:
            self.send(400,{'error':str(error)})
        except Exception as error:
            self.send(500,{'error':f'本地服务读取失败：{type(error).__name__}'})
        finally:
            if store:
                store.close()

    def do_POST(self):
        if not self.safe_host():
            return
        if self.headers.get('X-Workbench-Token') != self.server.token:
            self.send(403,{'error':'页面连接已过期，请刷新'})
            return
        if not self.headers.get('Content-Type','').startswith('application/json'):
            self.send(415,{'error':'请使用 JSON 请求'})
            return
        store = None
        try:
            size = int(self.headers.get('Content-Length','0'))
            path = urlsplit(self.path).path
            limit = 16_000_000 if path == '/api/inventory/import' else 4_000_000
            if not 0 < size <= limit:
                raise Invalid(f'请求为空或超过 {limit // 1_000_000} MB')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body,dict):
                raise Invalid('请求格式无效')
            store = Workbench(self.server.db_path)
            actions = {'/api/records':store.upsert,'/api/delete':store.delete,'/api/inbox/confirm':store.confirm,'/api/import':store.import_legacy,'/api/plans/finish':store.finish_plan,'/api/logs/adopt':store.adopt_external}
            if path in actions:
                result = actions[path](body)
            elif path == '/api/inventory/import':
                directory, _ = unit_map.external_directory(store,self.server.ecm,refresh_cache=True)
                result = ingest_inventory(store,body,external_devices=list(directory.values()))
            elif path == '/api/inventory/review':
                directory = unit_map.external_directory(store,self.server.ecm,refresh_cache=True)
                result = resolve_review(store,body,live_external=live_review_candidates(self.server.ecm,directory))
            elif path == '/api/unit-map/point':
                result = unit_map.save_point(store,self.server.ecm,body)
            elif path == '/api/unit-map/type':
                result = unit_map.set_type(store,self.server.ecm,body)
            elif path == '/api/unit-map/air':
                result = unit_map.set_air(store,self.server.ecm,body)
            elif path == '/api/unit-map/cabinet':
                result = unit_map.set_cabinet(store,self.server.ecm,body)
            elif path.startswith('/api/collector/'):
                collector=self.server.collector
                methods={'/api/collector/status':collector.status,'/api/collector/check':collector.check,'/api/collector/screen':collector.screen,'/api/collector/capture':collector.capture,'/api/collector/start':collector.start,'/api/collector/stop':collector.stop,'/api/collector/open':collector.status}
                if path in methods:
                    result=methods[path]()
                elif path=='/api/collector/config':
                    result=collector.save_config(body)
                elif path=='/api/collector/calibrate':
                    result=collector.calibrate(body.get('rect'))
                else:
                    raise Invalid('监控操作不存在')
            elif path.startswith('/api/field/'):
                if self.server.ecm.enabled:
                    self.send(409,{'error':'工况写入已由 ECM 管理，请打开独立管理页面；回滚插件后原接口可恢复','code':'ecm_owns_field_data','service_url':self.server.ecm.base_url})
                    return
                methods={'/api/field/import':field_data.import_csv,'/api/field/notes':field_data.note_action,'/api/field/settings':field_data.settings_action,'/api/field/migrate':field_data.migrate_legacy}
                if path=='/api/field/notes/resolve':
                    result=field_data.note_action(store,body,resolve=True)
                elif path in methods:
                    result=methods[path](store,body)
                else:
                    raise Invalid('现场数据操作不存在')
            elif path == '/api/suggest':
                raw = body.get('text','')
                if not isinstance(raw,str) or len(raw)>100000:
                    raise Invalid('草稿文字为空或过长')
                result = suggest(raw,store.state()['state']['devices'])
            elif path == '/api/logs/sync':
                from openclaw_logs import sync_logs
                result = sync_logs(store)
            elif path == '/api/shutdown':
                self.send(200,{'ok':True})
                threading.Thread(target=self.server.shutdown,daemon=True).start()
                return
            else:
                self.send(404,{'error':'未找到'})
                return
            self.send(200,result)
        except ECMUnavailable as error:
            self.send(503,{'error':str(error),'code':'ecm_unavailable'})
        except unit_map.FormConflict as error:
            self.send(409,dict(error=str(error),**error.detail))
        except Conflict as error:
            self.send(409,{'error':str(error)})
        except (Invalid,ValueError,TypeError) as error:
            self.send(400,{'error':str(error)})
        except Exception as error:
            self.send(500,{'error':f'本地服务保存失败：{type(error).__name__}'})
        finally:
            if store:
                store.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8766)
    parser.add_argument('--db',default=str(ROOT/'records.sqlite3'))
    args = parser.parse_args()
    Server(('127.0.0.1',args.port),args.db).serve_forever()
