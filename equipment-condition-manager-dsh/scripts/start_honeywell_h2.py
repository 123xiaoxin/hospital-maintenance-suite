"""Serve H2 offline assets in a dedicated SQLite copy. No source backup is opened."""
import argparse
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from ecm.honeywell.runtime import isolated_path
from ecm.honeywell.engineering import Engineering, parse_catalog
from ecm.storage import Store
from ecm.server import Server


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',default=str(ROOT/'artifacts/honeywell-h2/lab.sqlite3'))
    p.add_argument('--port',type=int,default=8772)
    p.add_argument('--catalog',action='append',default=[])
    p.add_argument('--confirm-offline-import',action='store_true')
    p.add_argument('--with-simulators',action='store_true',help='Optional self-owned Honeywell fixture and loopback UA only')
    p.add_argument('--import-only',action='store_true')
    a=p.parse_args(); db=isolated_path(a.db)
    if a.catalog and not a.confirm_offline_import:
        p.error('Use web preview/confirmation, or explicitly --confirm-offline-import for local lab import')
    catalogs=[parse_catalog({'content':Path(name).read_text('utf-8')}) for name in a.catalog]
    if not db.exists():
        db.parent.mkdir(parents=True,exist_ok=True)
    with Store(db) as store:
        for catalog in catalogs:
            print(json.dumps(Engineering(store).commit(catalog,True),ensure_ascii=False),flush=True)
    if a.import_only:
        return
    config={'honeywell_engineering':True}
    if a.with_simulators:
        config.update(honeywell_lab={'period':1,'stale_seconds':5},
                      v03_opc={'directory':str(db.parent/'opc-fixture'),'period':1,'stale_seconds':5})
    server=Server(('127.0.0.1',a.port),db,config)
    print(json.dumps({'url':f'http://127.0.0.1:{server.server_port}/#honeywell-engineering',
                      'database':str(db),'origin':'OFFLINE_ENGINEERING','hospital_communication':'NOT TESTED'}),flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__=='__main__':main()
