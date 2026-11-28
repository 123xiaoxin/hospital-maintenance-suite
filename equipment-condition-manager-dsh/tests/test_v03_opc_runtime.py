"""Actual encrypted loopback UA transport and SQLite/failure/restart lifecycle."""
import asyncio
from contextlib import closing
from copy import deepcopy
from datetime import datetime,timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from ecm.opc.lab_server import DynamicLabServer,LAB_TAGS
from ecm.opc.ua import ReadOnlyUA
from ecm.opc.model import normalize
from ecm.opc.persistence import ingest,read_store,current
from ecm.opc.runtime import LabRuntime
from ecm.storage import Store
from ecm.drivers.opc_ua import _library

ROOT=Path(__file__).resolve().parents[1]




def wait(check,message,timeout=12):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if check():return
        time.sleep(.1)
    raise AssertionError(message)


class RealUAAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=ROOT/'.test-temp')
        self.lab=await DynamicLabServer(Path(self.temp.name)/'fixture',period=.2).start()
        self.adapter=ReadOnlyUA(self.lab.config)
        self.points=[{'id':name,'unit':'','mapping':{'node_id':self.lab.nodes[name].nodeid.to_string()}} for name in (LAB_TAGS[0],'Int16','False')]
    async def asyncTearDown(self):
        await self.adapter.disconnect();await self.lab.stop();self.temp.cleanup()

    async def test_real_three_types_zero_false_both_timestamps_and_write_rejected_on_wire(self):
        await self.lab.set_scenario('zero')
        await self.adapter.connect()
        rows=await self.adapter.read_points(self.points)
        self.assertEqual([r['raw_type'] for r in rows],['Float','Int16','Boolean'])
        self.assertEqual([r['raw_value'] for r in rows],[0.0,0,False])
        self.assertIs(rows[2]['raw_value'],False)
        self.assertTrue(all(r['source_timestamp'] and r['server_timestamp'] and r['source_status_code']==0 for r in rows))
        client=self.adapter._client
        with self.assertRaises(_library().ua.UaStatusCodeError):
            await client.get_node(self.points[0]['mapping']['node_id']).write_value(99.0,_library().ua.VariantType.Float)
        self.assertEqual((await self.adapter.read_points(self.points))[0]['raw_value'],0.0)
        for name in ('write','write_points','call','start_device','stop_device'):
            self.assertFalse(hasattr(self.adapter,name))

    async def test_timestamp_subscription_bounded_notifications_and_resources_joined(self):
        await self.adapter.connect()
        queue=asyncio.Queue(maxsize=100)
        await self.adapter.subscribe(self.points,queue.put_nowait,200,5)
        seen=[]
        for _ in range(7):seen.append(await asyncio.wait_for(queue.get(),3))
        false_rows=[r for r in seen if r['point_id']=='False']
        self.assertTrue(false_rows)
        self.assertTrue(all(r['raw_value'] is False for r in false_rows))
        client=self.adapter._client
        await self.adapter.disconnect()
        self.assertIsNone(self.adapter._subscription)
        self.assertEqual(self.adapter._callbacks,set())
        tasks=[getattr(client,k,None) for k in ('_stale_watchdog_task','_supervisor_task','_renew_channel_task')]
        self.assertTrue(all(t is None or t.done() for t in tasks))
        publish=getattr(client.uaclient.session,'_publish_task',None)
        self.assertTrue(publish is None or publish.done())

    async def test_unauthorized_production_and_control_ids_block_before_client_or_network(self):
        with patch('asyncua.Client') as constructor,patch('asyncio.open_connection') as socket:
            for override in ({'endpoint':'opc.tcp://192.0.2.20:4840/'},
                             {'endpoint':'opc.tcp://localhost:4840/'},{'simulation':False},
                             {'laboratory_owned':False}, {'security_policy':'NoSecurity','security_mode':'None','allow_insecure_lab':True},
                             {'confirmed_node_ids':['ns=2;s=ECM._System.StartDevice']},
                             {'confirmed_node_ids':['ns=0;i=2258']}):
                with self.subTest(override=override),self.assertRaises(ValueError):ReadOnlyUA(dict(self.lab.config,**override))
            constructor.assert_not_called();socket.assert_not_called()
        await self.adapter.connect()
        with self.assertRaises(ValueError):await self.adapter.read_points([{'id':'bad','mapping':{'node_id':'ns=2;s=ECM.not_confirmed'}}])
        with self.assertRaises(ValueError):await self.adapter.subscribe(self.points,lambda row:None,period_ms=10)

    async def test_actual_network_read_timeout_is_bounded_and_recoverable(self):
        await self.adapter.connect()
        self.adapter.timeout=.2
        await self.lab.set_scenario('timeout')
        before=time.monotonic()
        with self.assertRaises(TimeoutError):await self.adapter.read_points(self.points)
        self.assertLess(time.monotonic()-before,2)
        self.assertFalse(self.adapter.connected)
        await self.lab.set_scenario('normal')
        self.adapter.timeout=1
        await self.adapter.connect()
        self.assertEqual(len(await self.adapter.read_points(self.points)),3)





if __name__=='__main__':unittest.main()
