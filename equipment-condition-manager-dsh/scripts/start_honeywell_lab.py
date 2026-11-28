"""Run a standalone Honeywell simulation using an isolated SQLite database."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ecm.honeywell.runtime import isolated_path
from ecm.server import Server
from ecm.storage import Store


def main():
    parser = argparse.ArgumentParser(description='ECM Honeywell SIMULATED laboratory; no hospital connection')
    parser.add_argument('--port', type=int, default=8771)
    parser.add_argument('--db', default=str(ROOT/'artifacts/honeywell-lab/monitor.sqlite3'))
    parser.add_argument('--period', type=float, default=1)
    parser.add_argument('--stale-seconds', type=float, default=5)
    parser.add_argument('--auto-start', action='store_true')
    parser.add_argument('--with-opc', action='store_true', help='Also run the existing owned loopback UA lab')
    args = parser.parse_args()
    database = isolated_path(args.db)
    if not database.exists():
        if args.with_opc:
            parser.error('Import the five synthetic WinCC laboratory tags into an isolated database first')
        with Store(database):
            pass
    settings = {'period': args.period, 'stale_seconds': args.stale_seconds}
    config = {'honeywell_lab': settings}
    if args.with_opc:
        config['v03_opc'] = dict(settings, directory=str(database.parent/'opc-fixture'))
    server = Server(('127.0.0.1', args.port), database, config)
    if args.auto_start:
        server.honeywell_runtime.start(True)
    print(json.dumps({'url': f'http://127.0.0.1:{server.server_port}/#honeywell-live',
                      'database': str(database), 'data_origin': 'SIMULATED', 'native_honeywell': 'BLOCKED'},
                     ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
