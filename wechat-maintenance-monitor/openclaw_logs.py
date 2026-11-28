"""只读同步 OpenClaw 正式 Markdown；不扫描临时文件或记忆日记。"""
import hashlib
import json
from pathlib import Path
import re

from core import now
from workbench import Invalid

ROOT = Path(__file__).resolve().parent


def journal_dir():
    config_path = ROOT/'integrations.json'
    if not config_path.exists():
        config_path = ROOT/'integrations.example.json'
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    return Path(config['openclaw_journal_dir']).expanduser()


def source_status():
    path = journal_dir()
    return {'path':str(path),'available':path.is_dir(),'mode':'只读快照，不回写 OpenClaw 或得到大脑'}


def sync_logs(store, directory=None):
    path = Path(directory) if directory else journal_dir()
    if not path.is_dir():
        raise Invalid('OpenClaw 正式日志目录不存在；已保存的快照仍可查看')
    imported = updated = unchanged = 0
    found = []
    with store.db:
        for file in sorted(path.iterdir()):
            if not file.is_file() or file.resolve().parent != path.resolve():
                continue
            daily = re.fullmatch(r'(\d{4}-\d{2}-\d{2})\.md',file.name)
            if not daily and file.name != '台账-手术室维修工单.md':
                continue
            if file.stat().st_size > 2_000_000:
                raise Invalid('日志文件超过 2 MB，整批同步取消')
            content = file.read_text(encoding='utf-8-sig')
            digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
            key = 'openclaw:'+file.name
            found.append(key)
            old = store.db.execute('SELECT content_hash FROM external_logs WHERE source_key=?',(key,)).fetchone()
            if old and old[0] == digest:
                unchanged += 1
                continue
            title = next((line.lstrip('# ').strip() for line in content.splitlines() if line.startswith('# ')), file.stem)
            store.db.execute('INSERT OR REPLACE INTO external_logs VALUES(?,?,?,?,?,?,?)',
                             (key,str(file),digest,daily[1] if daily else '',title,content,now()))
            if old:
                updated += 1
            else:
                imported += 1
    missing = [r[0] for r in store.db.execute('SELECT source_key FROM external_logs') if r[0] not in found]
    return {'imported':imported,'updated':updated,'unchanged':unchanged,'missingSources':missing}


def clean(text):
    return text.replace('**','').replace('`','').strip()


def ledger_rows(content):
    result = []
    active_date = ''
    for line in content.splitlines():
        if line.startswith('## '):
            match = re.search(r'(\d{4}-\d{2}-\d{2}).*工单',line)
            active_date = match[1] if match else ''
        if not active_date or not line.strip().startswith('|'):
            continue
        cells = [clean(c) for c in re.split(r'(?<!\\)\|',line.strip().strip('|'))]
        if len(cells) == 7 and re.fullmatch(r'W\d+',cells[0]):
            result.append(dict(zip(('externalId','location','type','fault','reporter','status','note'),cells), date=active_date,raw=line))
    return result
