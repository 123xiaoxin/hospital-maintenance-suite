"""Raw/type/time/quality/domain invariants and DA contract without COM claims."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from ecm.opc.model import normalize,RULE_VERSION
from ecm.opc.persistence import ingest,current,read_store,ensure
from ecm.opc.da import DAContractServer,ReadOnlyDA
from ecm.storage import Store
from ecm.wincc_types import normalize_wincc_type

ROOT=Path(__file__).resolve().parents[1]


def point(kind='float32',scale=None):
    raw={'float32':'32-位浮点数 IEEE 754','int16':'有符号的 16 位值','bool':'二进制变量'}[kind]
    return {'id':'p','device_id':'d','mapping_version':2,'unit':'','mapping':{'mapping_id':'MAP-existing',
        'type_conversion':normalize_wincc_type(raw,4),'format_adjustment_raw':'FloatToSignedWord' if scale else 'FloatToFloat',
        'linear_scaling':scale or {'enabled':False}}}


def incoming(value=0.0,raw_type='Float',code=0,when=None):
    when=when or datetime.now(timezone.utc).isoformat()
    return {'raw_value':value,'raw_type':raw_type,'source_status_code':code,
            'quality':'good','source_timestamp':when,'server_timestamp':when}


class NormalizationTests(unittest.TestCase):
    def test_zero_false_int16_and_float32_retain_original_types(self):
        for p,row in ((point(),incoming(0.0)),(point('bool'),incoming(False,'Boolean')),
                      (point('int16'),incoming(-32768,'Int16'))):
            result=normalize(p,row,'s','opc_ua')
            self.assertEqual(result['quality'],'good')
            self.assertEqual(result['raw_value'],row['raw_value'])
            self.assertIs(type(result['raw_value']),type(row['raw_value']))
            self.assertIsNotNone(result['value'])
            self.assertEqual(result['unit'],'')
            self.assertEqual(result['semantic_status'],'UNVERIFIED')
        self.assertEqual(normalize(point('bool'),incoming(False,'Boolean'),'s','opc_ua')['value'],0)

    def test_float32_rounding_overflow_type_mismatch_and_missing_are_not_good(self):
        result=normalize(point(),incoming(.1),'s','opc_ua')
        self.assertEqual(result['value'],0.10000000149011612)
        for row in (incoming(32768,'Int16'),incoming(1e100),incoming(float('nan')),
                    incoming(False,'Boolean'),incoming(None),incoming('18.6','String')):
            result=normalize(point(),row,'s','opc_ua')
            self.assertEqual(result['quality'],'bad')
            self.assertIsNone(result['value'])

    def test_original_quality_code_drives_ua_and_da_independently(self):
        for protocol,codes in (('opc_ua',[(0,'good'),(0x40000000,'uncertain'),(0x80000000,'bad')]),
                               ('opc_da_mock',[(192,'good'),(64,'uncertain'),(0,'bad')])):
            for code,expected in codes:
                result=normalize(point(),incoming(8.0,code=code),'s',protocol)
                self.assertEqual(result['quality'],expected)
                self.assertEqual(result['raw_quality_code'],code)
        result=normalize(point(),incoming(code=None),'s','opc_ua')
        self.assertEqual(result['quality'],'bad')
        self.assertIsNone(result['raw_quality_code'])

    def test_source_server_ingest_times_distinct_and_microseconds_retained(self):
        source=datetime.now(timezone.utc)-timedelta(seconds=1)
        server=source+timedelta(milliseconds=123)
        row=incoming(1.0,when=source.isoformat());row['server_timestamp']=server.isoformat()
        now=(server+timedelta(milliseconds=111)).isoformat()
        result=normalize(point(),row,'s','opc_ua',now=now)
        self.assertEqual(result['source_timestamp'],source.isoformat(timespec='microseconds').replace('+00:00','Z'))
        self.assertNotEqual(result['source_timestamp'],result['server_timestamp'])
        self.assertNotEqual(result['server_timestamp'],result['ingested_at'])

    def test_stale_missing_future_and_invalid_timestamps_hide_value(self):
        for value,expected in ((None,'bad'),('invalid','bad'),((datetime.now(timezone.utc)-timedelta(seconds=20)).isoformat(),'stale'),
                               ((datetime.now(timezone.utc)+timedelta(seconds=100)).isoformat(),'bad')):
            row=incoming(8.0);row['source_timestamp']=value
            result=normalize(point(),row,'s','opc_ua',stale_seconds=2)
            self.assertEqual(result['quality'],expected)
            self.assertIsNone(result['value'])

    def test_rtu_raw_value_scaled_once_internal_value_not_scaled_again(self):
        scale={'enabled':True,'coefficient':'0.1','offset':'0','as_from_raw':'-10000',
               'as_to_raw':'10000','os_from_raw':'-1000','os_to_raw':'1000'}
        p=point(scale=scale)
        raw=normalize(p,incoming(100,'Int16'),'s','opc_ua',domain='OPC_RAW_VALUE')
        internal=normalize(p,incoming(10.0,'Float'),'s','opc_ua',domain='WINCC_INTERNAL_VALUE')
        self.assertEqual(raw['value'],10.0)
        self.assertEqual(internal['value'],10.0)
        self.assertEqual(raw['conversion']['application_count'],1)
        self.assertEqual(internal['conversion']['application_count'],0)
        with self.assertRaises(ValueError):normalize(p,incoming(),'s','opc_ua',domain='UNKNOWN')

    def test_duplicate_key_ignores_server_clock_but_versions_values_and_quality_matter(self):
        row=incoming(1.0)
        first=normalize(point(),row,'s','opc_ua')
        later=deepcopy(row);later['server_timestamp']=datetime.now(timezone.utc).isoformat()
        self.assertEqual(first['event_key'],normalize(point(),later,'s','opc_ua')['event_key'])
        p=point();p['mapping_version']=3
        self.assertNotEqual(first['event_key'],normalize(p,row,'s','opc_ua')['event_key'])





class DAContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_device_quality_timestamp_zero_and_recovery_contract(self):
        row=incoming(False,'Boolean',192)
        fixture=DAContractServer({'Fixture.Bool':row})
        adapter=fixture.adapter
        await adapter.connect()
        fixture.publish_fixture('Fixture.Bool',incoming(True,'Boolean',64))
        self.assertIs((await adapter.read(['Fixture.Bool'],'CACHE'))[0]['raw_value'],False)
        new=(await adapter.read(['Fixture.Bool'],'DEVICE'))[0]
        self.assertIs(new['raw_value'],True)
        self.assertEqual(new['quality'],'uncertain')
        self.assertIsNone(new['server_timestamp'])
        self.assertEqual(new['com_wire_status'],'BLOCKED')
        await adapter.disconnect()
        with self.assertRaises(Exception):await adapter.read(['Fixture.Bool'])
        await adapter.connect();await adapter.read(['Fixture.Bool']);await adapter.disconnect()
        self.assertFalse(hasattr(adapter,'write'))
        with self.assertRaises(ValueError):ReadOnlyDA({},mode='COM')
        with self.assertRaises(ValueError):ReadOnlyDA({'_System.StartDevice':row})

    async def test_da_mock_timeout_is_bounded(self):
        adapter=ReadOnlyDA({'Fixture.Int':incoming(0,'Int16',192)})
        await adapter.connect();adapter.delay=.2
        with self.assertRaises(TimeoutError):await adapter.read(['Fixture.Int'],timeout=.05)
        await adapter.disconnect()


if __name__=='__main__':unittest.main()
