"""Transactional companion envelopes over existing ECM point identities/history."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone

from ..storage import Store, json_text, utc_now
from ..semantics import reading_contract
from .model import normalize

SCHEMA='''
CREATE TABLE IF NOT EXISTS opc_sample_metadata(
 reading_id TEXT PRIMARY KEY REFERENCES readings(id), mapping_id TEXT NOT NULL,
 protocol TEXT NOT NULL, raw_quality_code TEXT NOT NULL, server_timestamp TEXT,
 conversion_rule_version TEXT NOT NULL, conversion TEXT NOT NULL,
 ordering_status TEXT NOT NULL, event_key TEXT NOT NULL UNIQUE,
 test_source_status TEXT NOT NULL CHECK(test_source_status='SIMULATED'));
CREATE TABLE IF NOT EXISTS opc_current(
 point_id TEXT PRIMARY KEY REFERENCES measurement_points(id), reading_id TEXT REFERENCES readings(id),
 last_source_timestamp TEXT, last_attempt_at TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL);
'''


@contextmanager
def read_store(path):
    store=Store.__new__(Store)
    store.path=Path(path).resolve()
    store.db=sqlite3.connect(store.path.as_uri()+'?mode=ro',uri=True,timeout=1)
    store.db.row_factory=sqlite3.Row
    store.db.execute('BEGIN')
    try:yield store
    finally:store.close()


def ensure(store):
    for statement in SCHEMA.split(';'):
        if statement.strip():store.db.execute(statement)


def ingest(store, envelopes):
    added=duplicates=out_of_order=0
    with store.transaction():
        ensure(store)
        for item in envelopes:
            point=store.point(item['point_id'])
            source=store.source(item['source_id'])
            protocol_driver = {'opc_ua': 'opc_ua', 'opc_da_mock': 'opc_da', 'honeywell_sim': 'honeywell_sim'}
            if (point['mapping_version']!=item['mapping_version'] or point['mapping'].get('mapping_id')!=item['mapping_id']
                    or source['config'].get('simulation') is not True or not source['authorized']
                    or point['source_id']!=item['source_id'] or point['device_id']!=item['device_id']
                    or item.get('sample_origin')!='SIMULATED'
                    or item['protocol'] not in protocol_driver or source['driver_id']!=protocol_driver.get(item['protocol'])):
                raise ValueError('OPC sample version, provenance or authorization mismatch')
            existing=store.db.execute('SELECT reading_id FROM opc_sample_metadata WHERE event_key=?',(item['event_key'],)).fetchone()
            if existing:
                duplicates+=1
                continue
            old=store.db.execute('SELECT * FROM opc_current WHERE point_id=?',(item['point_id'],)).fetchone()
            late=bool(old and old['last_source_timestamp'] and item['source_timestamp'] and
                      item['source_timestamp']<old['last_source_timestamp'] and item['quality']!='bad')
            row={k:item[k] for k in ('point_id','device_id','source_id','raw_value','value','quality','unit',
                                    'mapping_version','observed_at','ingested_at','raw_type','source_timestamp','error')}
            row.update(id='OPC-'+item['event_key'],idempotency_key=item['event_key'],source_type=item['protocol'])
            store.insert_readings([row])
            store.db.execute('INSERT INTO opc_sample_metadata VALUES(?,?,?,?,?,?,?,?,?,?)',
                (row['id'],item['mapping_id'],item['protocol'],json_text(item['raw_quality_code']),
                 item['server_timestamp'],item['conversion']['rule_version'],json_text(item['conversion']),
                 'OUT_OF_ORDER' if late else 'IN_ORDER',item['event_key'],'SIMULATED'))
            added+=1
            out_of_order+=late
            if not late:
                source_time=item['source_timestamp'] if item['quality'] in ('good','uncertain') else (old['last_source_timestamp'] if old else None)
                store.db.execute('INSERT INTO opc_current VALUES(?,?,?,?,?,?) ON CONFLICT(point_id) DO UPDATE SET reading_id=excluded.reading_id,last_source_timestamp=excluded.last_source_timestamp,last_attempt_at=excluded.last_attempt_at,status=excluded.status,error=excluded.error',
                    (item['point_id'],row['id'],source_time,item['ingested_at'],item['quality'],item['error']))
            else:
                store.db.execute("UPDATE opc_current SET last_attempt_at=?,status='bad',error='OUT_OF_ORDER_SAMPLE' WHERE point_id=?",(item['ingested_at'],item['point_id']))
        if added:store._audit('ingest_opc_lab','readings','',{'added':added,'duplicates':duplicates,'out_of_order':out_of_order})
    return {'added':added,'duplicates':duplicates,'out_of_order':out_of_order}


def current(store, point_id, *, runtime=None, stale_seconds=5, now=None):
    point=store.point(point_id)
    honeywell=bool(point.get('source_id') and store.source(point['source_id'])['config'].get('honeywell_lab_runtime'))
    exists=store.db.execute("SELECT 1 FROM sqlite_master WHERE name='opc_current'").fetchone()
    row=store.db.execute('SELECT * FROM opc_current WHERE point_id=?',(point_id,)).fetchone() if exists else None
    reading=None
    if row and row['reading_id']:
        raw=store.db.execute('SELECT * FROM readings WHERE id=?',(row['reading_id'],)).fetchone()
        if raw:reading=reading_contract(store,store._decode(raw))
    status=(runtime or {}).get('state')
    error=(runtime or {}).get('error','') or (row['error'] if row else '')
    quality=row['status'] if row else 'bad'
    if reading and reading['mapping_version']!=point['mapping_version']:
        quality,error='bad','MAPPING_VERSION_CHANGED'
    if runtime is not None and status not in ('RUNNING','CONNECTED'):
        quality='stale' if status in ('STOPPED','FROZEN','STALE') else 'bad'
        error=error or 'LOCAL_LAB_NOT_COLLECTING'
    if honeywell:
        source=store.source(point['source_id'])
        if not source['authorized']:
            quality,error='stale','COLLECTION_NOT_AUTHORIZED'
    age=None
    if reading and reading.get('source_timestamp'):
        age=(datetime.fromisoformat((now or utc_now()).replace('Z','+00:00'))-
             datetime.fromisoformat(reading['source_timestamp'].replace('Z','+00:00'))).total_seconds()
        if age>stale_seconds and quality in ('good','uncertain'):
            quality,error='stale','SOURCE_NOT_UPDATED'
    if not reading:
        value=None
    else:
        valid=('good',) if honeywell else ('good','uncertain')
        value=reading['value'] if quality in valid else None
    return {'point_id':point_id,'mapping_id':point['mapping'].get('mapping_id'),
            'value':value,'quality':quality,'error':error,'reading':reading,
            'source_timestamp':reading.get('source_timestamp') if reading else None,
            'server_timestamp':reading.get('server_timestamp') if reading else None,
            'ingested_at':reading.get('ingested_at') if reading else None,
            'raw_quality_code':reading.get('raw_quality_code') if reading else None,
            'raw_type':reading.get('raw_type') if reading else None,
            'sample_origin':'SIMULATED','semantic_status':'UNVERIFIED','unit':point['unit'],
            'age_seconds':age,'historical_only':quality in ('bad','stale') or (honeywell and quality=='uncertain')}
