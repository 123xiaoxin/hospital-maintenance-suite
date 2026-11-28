import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from workbench import Workbench, Invalid, Conflict, suggest
from openclaw_logs import sync_logs, ledger_rows
from server import Server


def order(**changes):
    return dict({'deviceId':'','type':'报修','status':'待处理','date':'2026-10-07','location':'测试房间','assignee':'','fault':'机组漏水','process':'','parts':'','result':'','duration':0,'nextRemind':''},**changes)


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'records.sqlite3'
        self.store = Workbench(self.path)
        self.store.ingest('指定工作群',[{'kind':'text','raw':'机组不正常，维修未完成'}])
        self.message = self.store.inbox()['rows'][0]['id']

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_unknown_device_and_negation(self):
        draft = suggest('其他机组不正常，维修未完成',[{'id':'D1','name':'CT','code':'CT01'}])
        self.assertEqual(draft['deviceId'],'')
        self.assertEqual(draft['status'],'待处理')
        self.assertFalse(draft['feedback'])
        self.assertEqual(draft['date'],'')

    def test_ambiguous_device_is_not_assigned(self):
        self.assertEqual(suggest('1号机组与2号机组故障',[{'id':'D1','name':'1号机组'},{'id':'D2','name':'2号机组'}])['deviceId'],'')

    def test_confirm_once_and_keep_evidence(self):
        request = {'revision':0,'messageIds':[self.message],'action':'orders','record':order()}
        result = self.store.confirm(request)
        record = result['state']['orders'][0]
        self.assertEqual(record['sources'][0]['raw'],'机组不正常，维修未完成')
        self.assertEqual(self.store.inbox()['pending'],0)
        request['revision'] = 1
        with self.assertRaises(Conflict):
            self.store.confirm(request)
        self.assertEqual(len(self.store.state()['state']['orders']),1)

    def test_batch_failure_rolls_back(self):
        with self.assertRaises(Invalid):
            self.store.confirm({'revision':0,'messageIds':[self.message,999999],'action':'orders','record':order()})
        self.assertEqual(self.store.inbox()['pending'],1)
        self.assertEqual(self.store.state()['revision'],0)
        self.assertEqual(self.store.state()['state']['orders'],[])

    def test_completion_requires_result(self):
        with self.assertRaises(Invalid):
            self.store.upsert({'revision':0,'collection':'orders','record':order(status='已完成')})
        self.assertEqual(self.store.state()['revision'],0)

    def test_missing_date_rejected(self):
        with self.assertRaises(Invalid):
            self.store.confirm({'revision':0,'messageIds':[self.message],'action':'orders','record':order(date='')})
        self.assertEqual(self.store.inbox()['pending'],1)

    def test_stale_version_cannot_overwrite(self):
        self.store.upsert({'revision':0,'collection':'orders','record':order()})
        other = Workbench(self.path)
        try:
            with self.assertRaises(Conflict):
                other.upsert({'revision':0,'collection':'orders','record':order()})
        finally:
            other.close()

    def test_append_feedback_keeps_both_sources(self):
        result = self.store.confirm({'revision':0,'messageIds':[self.message],'action':'orders','record':order()})
        identifier = result['id']
        self.store.ingest('指定工作群',[{'kind':'text','raw':'机组不正常，维修未完成'},{'kind':'text','raw':'更换密封后试机正常'}])
        message = self.store.inbox()['rows'][0]['id']
        result = self.store.confirm({'revision':1,'messageIds':[message],'action':'append','targetId':identifier,'date':'2026-10-07','feedback':'更换密封并试机','status':'已完成','result':'试机正常'})
        record = result['state']['orders'][0]
        self.assertEqual(len(record['sources']),2)
        self.assertEqual(record['status'],'已完成')
        self.assertEqual(len(record['updates']),1)

    def test_ignore_keeps_message(self):
        self.store.confirm({'revision':0,'messageIds':[self.message],'action':'ignore'})
        self.assertEqual(self.store.inbox()['pending'],0)
        self.assertEqual(self.store.inbox(status='all')['total'],1)

    def test_legacy_import_is_additive_and_deduplicated(self):
        legacy={'devices':[],'orders':[dict(order(),id='OLD1')]}
        self.store.import_legacy({'revision':0,'data':legacy})
        with self.assertRaises(Invalid):
            self.store.import_legacy({'revision':1,'data':legacy})
        self.assertEqual(len(self.store.state()['state']['orders']),1)

    def test_reference_validation(self):
        with self.assertRaises(Invalid):
            self.store.upsert({'revision':0,'collection':'orders','record':order(deviceId='missing')})

    def test_formal_logs_only_and_idempotent(self):
        folder = Path(self.temp.name)/'logs'
        folder.mkdir()
        (folder/'2026-10-07.md').write_text('# 日志\n已检查机组',encoding='utf-8')
        (folder/'tmp_worklog.md').write_text('不该导入',encoding='utf-8')
        (folder/'INDEX.md').write_text('不该导入',encoding='utf-8')
        (folder/'sync_result.json').write_text('{}',encoding='utf-8')
        self.assertEqual(sync_logs(self.store,folder)['imported'],1)
        self.assertEqual(sync_logs(self.store,folder)['unchanged'],1)
        (folder/'2026-10-07.md').write_text('# 日志\n新增反馈',encoding='utf-8')
        self.assertEqual(sync_logs(self.store,folder)['updated'],1)
        self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM external_logs').fetchone()[0],1)

    def test_external_order_once_and_keeps_id(self):
        folder = Path(self.temp.name)/'logs'
        folder.mkdir()
        content='## 📅 2026-09-29 工单\n| W08 | 1间 | 漏水 | 冷凝水漏水 | 某师傅 | 处理中 | 待收尾 |\n\n## 统计\n| W99 | 不导入 | x | x | x | x | x |'
        (folder/'台账-手术室维修工单.md').write_text(content,encoding='utf-8')
        sync_logs(self.store,folder)
        self.assertEqual(len(ledger_rows(content)),1)
        request={'revision':0,'sourceKey':'openclaw:台账-手术室维修工单.md','externalId':'W08','sourceDate':'2026-09-29','record':order()}
        result=self.store.adopt_external(request)
        self.assertEqual(result['state']['orders'][0]['externalSource']['externalId'],'W08')
        request['revision']=1
        with self.assertRaises(Invalid):
            self.store.adopt_external(request)


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.server=Server(('127.0.0.1',0),Path(self.temp.name)/'db.sqlite3')
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.url=f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def test_state_and_origin_protection(self):
        with urlopen(self.url+'/api/state') as r:
            state=json.load(r)
        self.assertEqual(state['state']['devices'],[])
        payload=json.dumps({'revision':0,'collection':'orders','record':order()}).encode()
        req=Request(self.url+'/api/records',data=payload,headers={'Content-Type':'application/json','X-Workbench-Token':state['token'],'Origin':'https://example.invalid'})
        with self.assertRaises(HTTPError) as error:
            urlopen(req)
        self.assertEqual(error.exception.code,403)
        req=Request(self.url+'/api/records',data=payload,headers={'Content-Type':'application/json'})
        with self.assertRaises(HTTPError) as error:
            urlopen(req)
        self.assertEqual(error.exception.code,403)

    def test_sqlite_backup_contains_committed_data(self):
        store=Workbench(self.server.db_path)
        store.ingest('群',[{'kind':'text','raw':'备份证据'}])
        store.close()
        with urlopen(self.url+'/api/backup') as response:
            saved=response.read()
        backup=Path(self.temp.name)/'copy.sqlite3'
        backup.write_bytes(saved)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute('SELECT raw FROM messages').fetchone()[0],'备份证据')


if __name__ == '__main__':
    unittest.main()
