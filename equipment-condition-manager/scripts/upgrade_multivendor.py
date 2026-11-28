"""Controlled local reload, consistent backups and real workbench degradation.

Only the two fixed loopback applications and their existing databases are used.
Running collectors prevent reload. Neither application starts collection here.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from urllib.request import Request, ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
WORKBENCH = ROOT.parent / 'wechat-maintenance-monitor'
OPENER = build_opener(ProxyHandler({}))
APPS = [
    {'name': 'ecm', 'root': ROOT, 'db': ROOT / 'data/ecm.sqlite3', 'port': 8767,
     'prefix': '/api/v1', 'application': 'equipment-condition-manager', 'token_header': 'X-ECM-Token'},
    {'name': 'workbench', 'root': WORKBENCH, 'db': WORKBENCH / 'records.sqlite3', 'port': 8766,
     'prefix': '/api', 'application': 'wechat-maintenance-workbench', 'token_header': 'X-Workbench-Token'},
]


def call(app, path, data=None, token=''):
    headers = {'Content-Type': 'application/json', app['token_header']: token} if data is not None else {}
    request = Request(f"http://127.0.0.1:{app['port']}{app['prefix']}/{path}",
                      data=json.dumps(data).encode() if data is not None else None, headers=headers)
    with OPENER.open(request, timeout=5) as response:
        return json.load(response)


def health(app):
    try:
        result = call(app, 'health')
    except OSError:
        return None
    if result.get('application') != app['application']:
        raise ValueError('本机端口应用身份不符，停止升级')
    return result


def rows(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        result = {name: sorted([list(r) for r in db.execute('SELECT * FROM "' + name.replace('"', '""') + '"')],
                              key=lambda r: json.dumps(r, ensure_ascii=False)) for name in names}
        db.rollback()
        return result


def stop(app):
    if not health(app):
        return
    state = call(app, 'session' if app['name'] == 'ecm' else 'state')
    call(app, 'shutdown', {}, state['token'])
    for _ in range(60):
        if health(app) is None:
            return
        time.sleep(.2)
    raise RuntimeError('本机服务未安全退出：' + app['name'])


def start(app):
    if health(app):
        return
    command = [sys.executable, '-m', 'ecm.server'] if app['name'] == 'ecm' else [sys.executable, str(WORKBENCH / 'server.py')]
    command += ['--port', str(app['port']), '--db', str(app['db'])]
    with (app['root'] / ('data/multivendor-runtime.log' if app['name'] == 'ecm' else 'server.log')).open('a', encoding='utf-8') as log:
        process = subprocess.Popen(command, cwd=app['root'], stdout=log, stderr=log,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(60):
        if health(app):
            return
        if process.poll() is not None:
            raise RuntimeError('本机服务启动失败：' + app['name'])
        time.sleep(.2)
    raise RuntimeError('本机服务启动超时：' + app['name'])


def verify_rows(before, after):
    for name, originals in before.items():
        if name == 'schema_versions':
            assert all(row in after[name] for row in originals), name
        else:
            assert originals == after.get(name), '原表内容变化：' + name


def main():
    before_health = {}
    for app in APPS:
        before_health[app['name']] = health(app)
        if before_health[app['name']]:
            collector = call(app, 'collector/status')
            if any(collector.get(key) for key in ('running', 'capturing', 'manual_running', 'active_elsewhere', 'thread_alive')):
                raise ValueError('采集正在运行，须先受控停止：' + app['name'])
        if not app['db'].is_file():
            raise ValueError('找不到原数据库：' + app['name'])
    folder = ROOT.parent / 'ecm-backups' / ('multivendor-live-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    folder.mkdir(parents=True, exist_ok=False)
    originals, backups = {}, []
    for app in APPS:
        target = folder / (app['name'] + '-before.sqlite3')
        with closing(sqlite3.connect(app['db'].resolve().as_uri() + '?mode=ro', uri=True)) as source, closing(sqlite3.connect(target)) as saved:
            source.backup(saved)
        originals[app['name']] = rows(target)
        backups.append({'application': app['name'], 'file': str(target),
                        'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                        'counts': {name: len(data) for name, data in originals[app['name']].items()}})
    (folder / 'manifest.json').write_text(json.dumps({'backups': backups}, ensure_ascii=False, indent=2), encoding='utf-8')
    for app in APPS:
        stop(app)
        start(app)
        verify_rows(originals[app['name']], rows(app['db']))
    ecm, workbench = APPS
    assert health(ecm).get('edition') == 'multivendor'
    online = call(workbench, 'ecm/status')
    assert online['enabled'] and online['online'] and online['read_only']
    field = call(workbench, 'ecm/field')
    assert field['serviceUnavailable'] is False
    state_before = call(workbench, 'state')
    state_before.pop('token', None)
    try:
        stop(ecm)
        offline = call(workbench, 'ecm/status')
        assert offline['online'] is False
        assert call(workbench, 'ecm/field')['serviceUnavailable'] is True
        state_offline = call(workbench, 'state')
        state_offline.pop('token', None)
        assert state_before == state_offline
    finally:
        start(ecm)
    assert call(workbench, 'ecm/status')['online']
    for app in APPS:
        verify_rows(originals[app['name']], rows(app['db']))
    report = {'ok': True, 'verified_at': datetime.now(timezone.utc).isoformat(), 'before_health': before_health,
              'backups': backups, 'ecm_health': health(ecm), 'summary': call(ecm, 'summary'),
              'workbench_online': online, 'workbench_offline': offline,
              'workbench_samples_read': len(field.get('samples', [])),
              'workbench_work_orders_unchanged_while_ecm_offline': True,
              'original_tables_preserved': True, 'restart_persistence': True,
              'industrial_connections': 0, 'new_simulation_added_to_original_database': False}
    (ROOT / 'docs/multivendor-live-upgrade.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
