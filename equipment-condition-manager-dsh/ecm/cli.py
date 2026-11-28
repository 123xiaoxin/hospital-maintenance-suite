"""Local installation, migration, backup and recovery commands."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.request import Request, urlopen

from .storage import Store


def restore(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_file():
        raise ValueError('备份文件不存在')
    if output.exists():
        raise ValueError('恢复目标已存在；请恢复到新文件，检查后再受控切换')
    output.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)) as old:
        if old.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or old.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('备份完整性检查失败')
        with closing(sqlite3.connect(output)) as new:
            old.backup(new)
            if new.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or new.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('恢复完整性检查失败')
    return {'restored': str(output), 'integrity': 'ok'}


def main():
    parser = argparse.ArgumentParser(description='ECM 管理命令')
    parser.add_argument('--db', default=str(Path(__file__).resolve().parents[1]/'data'/'ecm.sqlite3'))
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('init')
    sub.add_parser('check')
    backup = sub.add_parser('backup')
    backup.add_argument('--output', required=True)
    recovery = sub.add_parser('restore')
    recovery.add_argument('--source', required=True)
    recovery.add_argument('--output', required=True)
    migration = sub.add_parser('migrate')
    migration.add_argument('--source', required=True)
    profile = sub.add_parser('load-profile')
    profile.add_argument('--file', required=True)
    for operation in ('health', 'stop', 'collector-start', 'collector-stop'):
        operation_parser = sub.add_parser(operation)
        operation_parser.add_argument('--url', default='http://127.0.0.1:8767')
    args = parser.parse_args()
    if args.command == 'restore':
        result = restore(args.source, args.output)
    elif args.command in ('health', 'stop', 'collector-start', 'collector-stop'):
        with urlopen(args.url+'/api/v1/health', timeout=3) as response:
            health = json.load(response)
        if health.get('application') != 'equipment-condition-manager':
            raise ValueError('目标端口不是 ECM 服务')
        if args.command == 'health':
            result = health
        else:
            with urlopen(args.url+'/api/v1/session', timeout=3) as response:
                token = json.load(response)['token']
            route = {'stop':'shutdown', 'collector-start':'collector/start', 'collector-stop':'collector/stop'}[args.command]
            request = Request(args.url+'/api/v1/'+route, data=b'{}', method='POST',
                              headers={'Content-Type':'application/json', 'X-ECM-Token': token})
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
    else:
        store = Store(args.db)
        try:
            if args.command == 'init':
                result = {'database': str(Path(args.db).resolve()), 'integrity': store.integrity()}
            elif args.command == 'check':
                result = {'integrity': store.integrity(), 'summary': store.summary()}
            elif args.command == 'backup':
                target = Path(args.output).resolve()
                if target.exists():
                    raise ValueError('备份目标已存在，请使用新路径')
                target.parent.mkdir(parents=True, exist_ok=True)
                store.backup(target)
                result = {'backup': str(target)}
            elif args.command == 'migrate':
                from .migration import migrate_legacy
                result = migrate_legacy(args.source, store)
            else:
                from .drivers.profiles import validate_profile
                data = json.loads(Path(args.file).read_text(encoding='utf-8-sig'))
                validate_profile(data)
                result = store.save_profile(data)
        finally:
            store.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
