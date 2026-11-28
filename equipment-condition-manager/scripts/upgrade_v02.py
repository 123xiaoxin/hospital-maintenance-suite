"""Apply this tested local release, with a consistent pre-upgrade copy and row checks."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
URL = 'http://127.0.0.1:8767/api/v1/'
DATABASE = ROOT/'data'/'ecm.sqlite3'


def get(path):
    with urlopen(URL+path, timeout=5) as response:
        return json.load(response)


def content(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('数据库完整性检查失败')
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        data = {name:sorted([list(row) for row in db.execute('SELECT * FROM "'+name.replace('"','""')+'"')],key=lambda row:json.dumps(row,ensure_ascii=False)) for name in tables}
        db.rollback()
    return data


def main():
    health = get('health')
    if health.get('application')!='equipment-condition-manager' or health.get('version')!='0.1.0':
        raise ValueError('此升级脚本只用于已核对的本机 ECM v0.1 服务，当前版本不符')
    state = get('collector/status')
    if any(state.get(key) for key in ('running','manual_running','active_elsewhere')):
        raise ValueError('采集仍在运行，请先安排受控停止，暂不重启服务')
    directory = ROOT.parent/'ecm-backups'/('v02-live-upgrade-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    directory.mkdir(parents=True,exist_ok=False)
    backup = directory/'ecm-before-upgrade.sqlite3'
    with closing(sqlite3.connect(DATABASE.resolve().as_uri()+'?mode=ro',uri=True)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
    before = content(backup)
    token = get('session')['token']
    request = Request(URL+'shutdown',data=b'{}',headers={'Content-Type':'application/json','X-ECM-Token':token})
    with urlopen(request,timeout=15) as response:
        json.load(response)
    deadline = time.monotonic()+15
    while time.monotonic()<deadline:
        try:
            get('health')
        except OSError:
            break
        time.sleep(.2)
    else:
        raise ValueError('旧 ECM 未完成停止；保留备份，暂不启动新服务')
    run = subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ROOT/'scripts'/'start.ps1'),'-NoBrowser'],
                         cwd=ROOT,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=45)
    if run.returncode:
        raise RuntimeError('新 ECM 启动失败；升级前一致性备份位于 '+str(backup))
    after = content(DATABASE)
    for name,rows in before.items():
        if name=='schema_versions':
            if not all(row in after[name] for row in rows):
                raise ValueError('升级丢失旧Schema版本记录')
        elif after.get(name)!=rows:
            raise ValueError('升级前后原数据表内容发生变化：'+name)
    health, collector = get('health'), get('collector/status')
    if health['version']!='0.2.0' or collector['running']:
        raise ValueError('新版本或默认采集状态检查失败')
    report = {'ok':True,'upgraded_at':datetime.now(timezone.utc).isoformat(),
              'url':URL.removesuffix('api/v1/'),'backup':str(backup),'backup_sha256':hashlib.sha256(backup.read_bytes()).hexdigest(),
              'version':health['version'],'api_version':health['api_version'],'original_tables_preserved':True,
              'original_table_counts':{name:len(rows) for name,rows in before.items()},
              'schema_versions':[row[0] for row in after['schema_versions']],
              'collector_default_stopped':True,'summary':get('summary'),
              'simulated_equipment_loaded_into_live_database':False,'workbench_restarted':False}
    (ROOT/'docs'/'v02-live-upgrade.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
