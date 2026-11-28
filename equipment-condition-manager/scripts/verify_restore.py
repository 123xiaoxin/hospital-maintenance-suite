"""Create a consistent ECM backup, restore to a new file, and compare every row."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ecm.cli import restore
from ecm.storage import Store, canonical_path, json_text, utc_now


def fingerprint(path):
    with closing(sqlite3.connect(canonical_path(path).as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        integrity = [row[0] for row in db.execute('PRAGMA integrity_check')]
        references = db.execute('PRAGMA foreign_key_check').fetchall()
        if integrity != ['ok'] or references:
            raise ValueError('恢复验证发现完整性或关联错误')
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        contents, counts = {}, {}
        for name in tables:
            rows = [list(row) for row in db.execute('SELECT * FROM "' + name.replace('"', '""') + '"')]
            contents[name] = sorted(rows, key=json_text)
            counts[name] = len(rows)
        db.rollback()
    return {'counts': counts, 'content_sha256': hashlib.sha256(json_text(contents).encode()).hexdigest(), 'integrity': 'ok', 'foreign_key_errors': 0}


def main():
    parser = argparse.ArgumentParser(description='ECM consistent backup and real restore verification')
    parser.add_argument('--db', default=str(ROOT / 'data' / 'ecm.sqlite3'))
    parser.add_argument('--directory', required=True)
    parser.add_argument('--report', default=str(ROOT / 'docs' / 'backup-restore-report.json'))
    args = parser.parse_args()
    directory = canonical_path(args.directory)
    directory.mkdir(parents=True, exist_ok=True)
    backup = directory / 'ecm-backup.sqlite3'
    restored = directory / 'ecm-restored.sqlite3'
    with Store(args.db) as store:
        store.backup(backup)
    restore(backup, restored)
    before, after = fingerprint(backup), fingerprint(restored)
    if before != after:
        raise ValueError('备份与恢复记录或哈希不一致')
    report = {'verified_at': utc_now(), 'source': str(canonical_path(args.db)), 'backup': str(backup),
              'restored': str(restored), 'all_records_equal': True, **after}
    target = canonical_path(args.report)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
