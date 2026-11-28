"""Native ECM transactions and loopback HTTP, with clearly classified in-process fixtures."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ecm.acquisition import ReadSession, capabilities
from ecm.honeywell.monitor import CONFIG, HoneywellNativeAdapter, HoneywellSimulationDriver
from ecm.honeywell.runtime import HoneywellRuntime, SOURCE_ID, register, isolated_path
from ecm.opc.model import normalize
from ecm.opc.persistence import ingest, read_store, current
from ecm.server import Server
from ecm.storage import Store, utc_now
from integrations.maintenance_workbench.adapter import ECMAdapter
ROOT = Path(__file__).resolve().parents[1]






class SessionContractTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=ROOT/'.test-temp')
        self.db=Path(self.temp.name)/'contract.sqlite3'
        with Store(self.db) as store:self.points=register(store,.1)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_common_honeywell_contract_health_whitelist_and_no_write(self):
        driver=HoneywellSimulationDriver(dict(CONFIG))
        session=ReadSession(driver,self.points,SOURCE_ID,'honeywell_sim')
        await session.connect()
        try:
            self.assertTrue((await session.health_check())['connected'])
            self.assertEqual(len(await session.read_points([p['id'] for p in self.points])),5)
            for ids in (['unknown'],[self.points[0]['id']]*2,[]):
                with self.assertRaises(ValueError):await session.read_points(ids)
            with self.assertRaises(NotImplementedError):await session.subscribe([self.points[0]['id']],lambda r:None)
            for name in ('write','write_points','start_device','stop_device','call'):
                self.assertFalse(hasattr(session,name));self.assertFalse(hasattr(driver,name))
        finally:await session.disconnect()
        self.assertFalse((await session.health_check())['connected'])

    async def test_native_and_unapproved_targets_blocked_without_socket(self):
        with patch('socket.socket',side_effect=AssertionError('No network permitted')):
            for config in ({'simulation':False},dict(CONFIG,host='127.0.0.1'),dict(CONFIG,host='192.0.2.1')):
                with self.assertRaises(ValueError):HoneywellSimulationDriver(config)
            with self.assertRaises(ValueError):await HoneywellNativeAdapter().connect()
            self.assertEqual(HoneywellNativeAdapter().capabilities()['field_status'],'BLOCKED')

    async def test_da_mock_uses_same_contract_without_becoming_native(self):
        from ecm.opc.da import ReadOnlyDA
        points=deepcopy(self.points[:1]);points[0]['mapping']['item_id']='ECM.temperature'
        adapter=ReadOnlyDA({'ECM.temperature':{'raw_value':0.0,'raw_type':'Float32',
                            'source_timestamp':utc_now(),'source_status_code':192}})
        session=ReadSession(adapter,points,SOURCE_ID,'opc_da_mock')
        await session.connect()
        try:
            r=(await session.read_points([points[0]['id']]))[0]
            self.assertEqual(r['protocol'],'opc_da_mock');self.assertEqual(r['raw_quality_code'],192)
            self.assertEqual(r['value'],0);self.assertIsNone(r['server_timestamp'])
            self.assertEqual((await session.health_check())['com_wire_status'],'BLOCKED')
        finally:await session.disconnect()

    async def test_real_loopback_ua_read_and_subscription_share_contract(self):
        from ecm.opc.lab_server import DynamicLabServer,LAB_TAGS
        from ecm.opc.ua import ReadOnlyUA
        lab=await DynamicLabServer(Path(self.temp.name)/'fixture',period=.2).start()
        points=deepcopy(self.points[:1]);points[0]['mapping']['node_id']=lab.nodes[LAB_TAGS[0]].nodeid.to_string()
        session=ReadSession(ReadOnlyUA(lab.config),points,SOURCE_ID,'opc_ua')
        try:
            await session.connect()
            r=(await session.read_points([points[0]['id']]))[0]
            self.assertEqual(r['protocol'],'opc_ua');self.assertEqual(r['raw_quality_code'],0)
            self.assertTrue(r['source_timestamp']);self.assertTrue(r['server_timestamp'])
            queue=asyncio.Queue(maxsize=20)
            await session.subscribe([points[0]['id']],queue.put_nowait,200,5)
            self.assertEqual((await asyncio.wait_for(queue.get(),4))['sample_origin'],'SIMULATED')
        finally:await session.disconnect();await lab.stop()


if __name__=='__main__':unittest.main()
