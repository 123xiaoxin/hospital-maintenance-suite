import json
import tempfile
import threading
import unittest
from pathlib import Path
from PIL import Image
from collector_service import Collector
from core import Store, DEFAULT_MENTION_NAMES
from workbench import Workbench, Invalid
from field_data import import_csv, read_field, note_action, migrate_legacy


class FakeDesktop:
    def __init__(self):
        self.called=threading.Event()
        self.gate=threading.Event()
        self.gate.set()
        self.leased=False
    def acquire(self):
        if self.leased: raise RuntimeError('already running')
        self.leased=True
    def release(self): self.leased=False
    def screen(self): return Image.new('RGB',(200,200))
    def pixels(self,rect): return (0,)*30
    def locked(self): return False
    def emergency(self): return False
    def idle(self): return 100
    def capture(self):
        self.called.set()
        self.gate.wait(3)
        return {'captures':[{'group':'测试群','messages':[{'kind':'text','raw':'@'+DEFAULT_MENTION_NAMES[0]+' 请调温'}, {'kind':'text','raw':'其他聊天不保存'}]}]}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.db=root/'records.sqlite3'
        config=root/'config.json'
        config.write_text(json.dumps(dict(groups=['测试群'],mention_names=list(DEFAULT_MENTION_NAMES),poll_seconds=.01,change_threshold=12,cooldown_seconds=20,idle_seconds=2,icon_rect=[10,10,30,30])),encoding='utf-8')
        self.hw=FakeDesktop()
        self.c=Collector(self.db,config,self.hw)
    def tearDown(self):
        self.hw.gate.set()
        self.c.stop(wait=True)
        self.temp.cleanup()
    def test_manual_filter_and_dedup(self):
        self.assertEqual(self.c.capture()['lastSaved'],1)
        self.assertEqual(self.c.capture()['lastSaved'],0)
        s=Store(self.db)
        self.assertEqual(s.db.execute('select count(*) from messages').fetchone()[0],1)
        s.close()
        self.assertFalse(self.hw.leased)
    def test_calibration_start_stop(self):
        with self.assertRaises(Invalid): self.c.start()
        with self.assertRaises(Invalid): self.c.calibrate([0,0,200,200])
        self.c.calibrate()
        self.c.start()
        self.assertTrue(self.hw.called.wait(2))
        with self.assertRaises(Invalid): self.c.start()
        self.c.stop(wait=True)
        self.assertFalse(self.c.status()['running'])
        self.assertFalse(self.hw.leased)
    def test_stop_during_capture_does_not_save(self):
        self.hw.gate.clear()
        self.c.calibrate()
        self.c.start()
        self.assertTrue(self.hw.called.wait(2))
        self.c.stop()
        self.hw.gate.set()
        self.c.stop(wait=True)
        self.assertFalse(self.db.exists())


class FieldTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.s=Workbench(Path(self.temp.name)/'records.sqlite3')
        result=self.s.upsert({'revision':0,'collection':'devices','record':{'name':'测试机组','code':'AHU-1','status':'在用'}})
        self.device=result['id']
    def tearDown(self):
        self.s.close()
        self.temp.cleanup()
    def body(self,**kw): return dict(revision=self.s.state()['revision'],**kw)
    def csv(self,rows): return import_csv(self.s,self.body(csv='device_id,timestamp,point,value,unit\n'+rows))
    def test_csv_atomic_dedup_and_reference(self):
        row='AHU-1,2026-10-07T08:00:00+08:00,温度,20,C\n'
        with self.assertRaises(Invalid): self.csv(row+'UNKNOWN,2026-10-07T08:00:00+08:00,温度,21,C')
        self.assertEqual(read_field(self.s)['total'],0)
        self.assertEqual(self.csv(row)['imported'],1)
        self.assertEqual(self.csv(row)['skipped'],1)
        with self.assertRaises(Invalid): self.csv(row.replace(',20,C',',20,F'))
        with self.assertRaises(Invalid): self.s.delete(self.body(collection='devices',id=self.device))
        self.assertEqual(read_field(self.s)['samples'][0]['timestamp'],'2026-10-07T00:00:00.000Z')
    def test_notes_and_demo_isolation(self):
        note=note_action(self.s,self.body(deviceId=self.device,phenomenon='温度偏低'))
        with self.assertRaises(Invalid): note_action(self.s,self.body(id=note['id'],conclusion=''),True)
        note_action(self.s,self.body(id=note['id'],conclusion='现场测温已恢复'),True)
        self.assertEqual(read_field(self.s)['notes'][0]['status'],'resolved')
        self.assertTrue(read_field(self.s,mode='demo')['samples'])
        self.assertEqual(read_field(self.s)['total'],0)
    def test_migration_shared_device_and_once(self):
        legacy={'devices':[{'id':'AHU-1','name':'测试机组'}],'samples':[],'notes':[]}
        migrate_legacy(self.s,self.body(data=legacy))
        self.assertEqual(len(self.s.state()['state']['devices']),1)
        with self.assertRaises(Invalid): migrate_legacy(self.s,self.body(data=legacy))


if __name__=='__main__': unittest.main()
