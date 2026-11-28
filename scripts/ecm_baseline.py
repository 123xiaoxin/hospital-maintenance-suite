"""Capture the existing workspace without modifying source databases."""
import hashlib
import json
import sqlite3
import subprocess
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / 'ecm-backups' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
DEST.mkdir(parents=True, exist_ok=False)
status = subprocess.run(['git', 'status', '--short'], cwd=ROOT, capture_output=True, text=True)
(DEST / 'git-status.txt').write_text(status.stdout + status.stderr, encoding='utf-8')
manifest = {'created_at': datetime.now(timezone.utc).isoformat(), 'databases': [], 'files': {}}
excluded = {'.git', 'node_modules', '__pycache__', 'backups', 'artifacts', 'ecm-backups'}
with zipfile.ZipFile(DEST / 'original-source.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
    for directory in ('maintenance-app', 'wechat-maintenance-monitor'):
        for path in (ROOT / directory).rglob('*'):
            if not path.is_file() or any(p in excluded for p in path.relative_to(ROOT).parts):
                continue
            if path.suffix in ('.sqlite3', '.sqlite', '.db') or path.name.endswith(('-wal', '-shm')):
                continue
            data = path.read_bytes()
            name = path.relative_to(ROOT).as_posix()
            archive.writestr(name, data)
            manifest['files'][name] = hashlib.sha256(data).hexdigest()
for directory in ('maintenance-app', 'wechat-maintenance-monitor'):
    for path in (ROOT / directory).rglob('*'):
        if not path.is_file() or path.suffix not in ('.sqlite3', '.sqlite', '.db') or 'node_modules' in path.parts:
            continue
        relative = path.relative_to(ROOT)
        target = DEST / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source, closing(sqlite3.connect(target)) as saved:
            source.backup(saved)
            tables = [r[0] for r in saved.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            counts = {t: saved.execute('SELECT COUNT(*) FROM "' + t.replace('"', '""') + '"').fetchone()[0] for t in tables}
            integrity = saved.execute('PRAGMA integrity_check').fetchone()[0]
        manifest['databases'].append({'source': relative.as_posix(), 'backup': str(target), 'counts': counts, 'integrity': integrity})
(DEST / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'backup': str(DEST), 'source_files': len(manifest['files']), 'databases': manifest['databases']}, ensure_ascii=False))
