import csv
import tempfile
import unittest
from pathlib import Path

from core import ChangeDetector, Store, appended, hint, safe_cell, mentions_target, DEFAULT_MENTION_NAMES


class AlignmentTests(unittest.TestCase):
    def test_repeated_capture_is_idempotent(self):
        self.assertEqual(appended(["a", "b"], ["a", "b"])[0], [])

    def test_scroll_forward_preserves_identical_messages(self):
        self.assertEqual(appended(["a", "b"], ["b", "b", "c"])[0], ["b", "c"])

    def test_first_capture_is_labelled_history(self):
        new, label = appended([], ["a"])
        self.assertEqual(new, ["a"])
        self.assertIn("可见历史", label)

    def test_missing_overlap_preserves_evidence_and_warns(self):
        new, label = appended(["a"], ["b", "c"])
        self.assertEqual(new, ["b", "c"])
        self.assertIn("需核对", label)

    def test_old_subset_is_not_added(self):
        self.assertEqual(appended(["a", "b", "c"], ["b"])[0], [])


class DetectorTests(unittest.TestCase):
    def test_single_frame_noise_does_not_trigger(self):
        detector = ChangeDetector([0]*10)
        self.assertFalse(detector.feed([100]*10)[0])
        for _ in range(6):
            self.assertFalse(detector.feed([0]*10)[0])
        self.assertFalse(detector.feed([100]*10)[0])

    def test_alternating_flash_triggers(self):
        detector = ChangeDetector([0]*10)
        self.assertFalse(detector.feed([100]*10)[0])
        self.assertFalse(detector.feed([0]*10)[0])
        self.assertTrue(detector.feed([100]*10)[0])

    def test_two_changed_frames_trigger(self):
        detector = ChangeDetector([0]*10)
        self.assertFalse(detector.feed([100]*10)[0])
        self.assertTrue(detector.feed([100]*10)[0])

    def test_small_changes_ignored(self):
        detector = ChangeDetector([50]*10)
        self.assertFalse(detector.feed([53]*10)[0])

    def test_shape_change_rejected(self):
        with self.assertRaises(ValueError):
            ChangeDetector([0]*10).feed([100]*9)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/"records.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_persistence_and_repeated_capture(self):
        messages = [{"kind":"text", "raw":"AHU-08 漏水，请处理"}]
        self.assertEqual(self.store.ingest("工作群", messages), 1)
        self.assertEqual(self.store.ingest("工作群", messages), 0)
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(len(self.store.rows()), 1)
        self.assertEqual(self.store.ingest("工作群", messages), 0)

    def test_groups_are_independent(self):
        messages = [{"kind":"text", "raw":"同一条消息"}]
        self.assertEqual(self.store.ingest("甲群", messages), 1)
        self.assertEqual(self.store.ingest("乙群", messages), 1)

    def test_literal_search(self):
        self.store.ingest("群", [{"kind":"text", "raw":"湿度50%"}, {"kind":"text", "raw":"AHU_08"}])
        self.assertEqual(len(self.store.rows("%")), 1)
        self.assertEqual(len(self.store.rows("_")), 1)

    def test_csv_preserves_multiline_and_blocks_formula(self):
        self.store.ingest("群", [{"kind":"text", "raw":"=1+1\n第二行,逗号"}])
        row_id = self.store.rows()[0]["id"]
        self.store.review(row_id, "已核对", "  @SUM(A1:A3)")
        path = Path(self.temp.name)/"out.csv"
        self.store.export(path)
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.reader(file))
        self.assertEqual(rows[1][3], "'=1+1\n第二行,逗号")
        self.assertEqual(rows[1][7], "已核对")
        self.assertTrue(rows[1][8].startswith("'"))

    def test_invalid_review_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.review(1, "已完成", "")

    def test_no_fabricated_completion(self):
        self.assertIn("待确认", hint("尚未修好，但是说恢复正常了"))
        self.assertEqual(hint("收到"), "其他群消息")
        self.assertEqual(safe_cell("正常记录"), "正常记录")


class MentionTests(unittest.TestCase):
    names = ('技术员甲', '技术员乙')

    def test_example_group_nicknames(self):
        for raw in ('@示例维修组  技术员甲101（净化） 请处理', '请@示例维修组 技术员甲101(净化)，看看', '＠示例维修组\u2005\u2005技术员甲101（净化）\u2005机组漏水', '@示例维修组-_-技术员乙 请检查', '@示例维修组-_-技术员乙'):
            with self.subTest(raw=raw):
                self.assertTrue(mentions_target(raw,DEFAULT_MENTION_NAMES))

    def test_reject_short_names_and_similar_nicknames(self):
        for raw in ('@技术员甲 请处理', '@技术员乙 请处理', '示例维修组-_-技术员乙：收到', '@示例维修组-_-技术员乙助手 请检查', '@示例维修组 技术员甲102（净化） 请处理', '@示例维修组 技术员甲101（其他） 请处理'):
            with self.subTest(raw=raw):
                self.assertFalse(mentions_target(raw,DEFAULT_MENTION_NAMES))

    def test_visible_and_accessible_spacing(self):
        visible='@示例维修组 技术员甲101 （净化） 示例设备申请调整温度'
        accessible='@示例维修组  技术员甲101（净化）\u2005示例设备申请调整温度'
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'db.sqlite3',mention_names=DEFAULT_MENTION_NAMES)
            try:
                self.assertTrue(mentions_target(visible,DEFAULT_MENTION_NAMES))
                self.assertTrue(mentions_target(accessible,DEFAULT_MENTION_NAMES))
                self.assertEqual(store.ingest('指定工作群',[{'kind':'text','raw':accessible}]),1)
                self.assertEqual(store.rows()[0]['raw'],accessible)
                self.assertEqual(store.ingest('指定工作群',[{'kind':'text','raw':accessible}]),0)
            finally:
                store.close()

    def test_either_target_and_unicode_spacing(self):
        for raw in ('@技术员甲 请处理', '@技术员乙\u2005机组漏水', '请@技术员甲，看看这里', '＠技术员乙：报修', '@技术员甲', '@技术员乙\n检查', '@技术员甲 @技术员乙 请处理'):
            with self.subTest(raw=raw):
                self.assertTrue(mentions_target(raw,self.names))

    def test_no_bare_names_other_mentions_or_prefixes(self):
        for raw in ('技术员甲修好了', '技术员乙：收到', '@技术员丙 请处理', '@所有人', '@技术员甲助手 请处理', '@技术员乙2 请处理', '@@技术员甲', 'abc@技术员甲'):
            with self.subTest(raw=raw):
                self.assertFalse(mentions_target(raw,self.names))

    def test_filter_before_persistence_and_keep_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'db.sqlite3',mention_names=self.names)
            try:
                initial=[{'kind':'text','raw':'不应保存的私聊式杂聊'}, {'kind':'text','raw':'@技术员甲 请处理'}]
                self.assertEqual(store.ingest('群',initial),1)
                self.assertEqual(store.ingest('群',initial),0)
                next_screen=initial+[{'kind':'text','raw':'另一条不应保存的杂聊'},{'kind':'text','raw':'@技术员乙 请检查'}]
                self.assertEqual(store.ingest('群',next_screen),1)
                self.assertEqual(len(store.rows()),2)
                encoded=store.db.execute('SELECT contents FROM snapshots').fetchone()[0]
                self.assertNotIn('杂聊',encoded)
                self.assertNotIn('@技术员甲',encoded)
            finally:
                store.close()

    def test_empty_match_does_not_create_message(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'db.sqlite3',mention_names=self.names)
            try:
                self.assertEqual(store.ingest('群',[{'kind':'text','raw':'收到'}]),0)
                self.assertEqual(len(store.rows()),0)
            finally:
                store.close()

    def test_pruned_message_id_is_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'db.sqlite3'
            store=Store(path)
            store.ingest('群',[{'kind':'text','raw':'旧消息'}])
            old_id=store.rows()[0]['id']
            with store.db:
                store.db.execute('DELETE FROM messages')
            store.close()
            store=Store(path,mention_names=self.names)
            try:
                store.ingest('群',[{'kind':'text','raw':'@技术员乙 新报修'}])
                self.assertGreater(store.rows()[0]['id'],old_id)
            finally:
                store.close()

    def test_legacy_snapshot_migration_preserves_dedup(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'db.sqlite3'
            store=Store(path)
            message={'kind':'text','raw':'@技术员甲 请处理'}
            store.ingest('群',[message])
            with store.db:
                store.db.execute("DELETE FROM capture_meta WHERE key='fingerprints_v1'")
                store.db.execute('UPDATE snapshots SET contents=?',('[ ["text", "@技术员甲 请处理"] ]',))
            store.close()
            store=Store(path,mention_names=self.names)
            try:
                self.assertEqual(store.ingest('群',[message]),0)
                self.assertNotIn('技术员甲',store.db.execute('SELECT contents FROM snapshots').fetchone()[0])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
