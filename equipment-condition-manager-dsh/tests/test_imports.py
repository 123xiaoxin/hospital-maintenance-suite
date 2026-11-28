from pathlib import Path
import shutil
import unittest
from uuid import uuid4

from ecm.imports import Imports
from ecm.storage import Store


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(__file__).resolve().parents[1] / '.test-temp' / ('imports-' + uuid4().hex)
        self.directory.mkdir(parents=True)
        self.store = Store(self.directory / 'ecm.sqlite3')
        self.store.save_device({'id': 'MON-1', 'code': 'AHU-1', 'name': '设备'})
        self.imports = Imports(self.store)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.directory)

    def csv(self, value=18, name='温度', time='2026-10-08T10:00:00+08:00'):
        return f'device_id,timestamp,point,value,unit\nAHU-1,{time},{name},{value},degC\n'

    def test_preview_has_no_history_then_commit_survives_new_request(self):
        preview = self.imports.preview({'csv': self.csv()})
        self.assertTrue(preview['can_commit'])
        self.assertEqual(preview['total'], 1)
        self.assertEqual(self.store.summary()['readings'], 0)
        self.assertEqual(self.store.summary()['points'], 0)
        self.store.close()
        self.store = Store(self.directory / 'ecm.sqlite3')
        result = Imports(self.store).commit({'preview_id': preview['preview_id']})
        self.assertEqual(result['imported'], 1)
        repeated = Imports(self.store).commit({'preview_id': preview['preview_id']})
        self.assertTrue(repeated['repeated'])
        self.assertEqual(self.store.summary()['readings'], 1)

    def test_repeat_file_dedupes_but_same_values_other_times_survive(self):
        first = self.imports.preview({'csv': self.csv()})
        self.imports.commit(first)
        repeated = self.imports.preview({'csv': self.csv()})
        self.assertEqual(repeated['duplicates'], 1)
        self.assertEqual(self.imports.commit(repeated)['skipped'], 1)
        next_reading = self.imports.preview({'csv': self.csv(time='2026-10-08T10:01:00+08:00')})
        self.assertEqual(self.imports.commit(next_reading)['imported'], 1)

    def test_conflicting_identity_and_bad_line_prevents_entire_commit(self):
        first = self.imports.preview({'csv': self.csv()})
        self.imports.commit(first)
        conflict = self.imports.preview({'csv': self.csv(value=19)})
        self.assertFalse(conflict['can_commit'])
        with self.assertRaises(ValueError):
            self.imports.commit(conflict)
        invalid = self.imports.preview({'csv': self.csv() + 'UNKNOWN,2026-10-08T02:00:00Z,温度,22,degC\n'})
        self.assertFalse(invalid['can_commit'])
        self.assertEqual(len(invalid['errors']), 1)
        self.assertEqual(self.store.summary()['readings'], 1)

    def test_column_mapping_and_upstream_record_ids_preserve_same_time_samples(self):
        csv_text = '设备,时间,测点,读数,单位,编号\nAHU-1,2026-10-08T02:00:00Z,温度,18,degC,r1\nAHU-1,2026-10-08T02:00:00Z,温度,18,degC,r2\n'
        mapping = dict(zip(('device_id', 'timestamp', 'point', 'value', 'unit', 'record_id'), ('设备', '时间', '测点', '读数', '单位', '编号')))
        preview = self.imports.preview({'csv': csv_text, 'column_mapping': mapping})
        self.assertTrue(preview['can_commit'])
        self.assertEqual(self.imports.commit(preview)['imported'], 2)

    def test_units_naive_times_and_infinite_values_report_line_errors(self):
        for raw in (self.csv(value='inf'), self.csv(time='2026-10-08T10:00:00')):
            preview = self.imports.preview({'csv': raw})
            self.assertFalse(preview['can_commit'])
            self.assertEqual(preview['errors'][0]['row'], 2)

    def test_commit_rolls_back_source_and_point_created_before_conflict(self):
        preview = self.imports.preview({'csv': self.csv()})
        self.store.save_point({'id': 'new-conflict', 'device_id': 'MON-1', 'name': '温度', 'unit': 'K'})
        with self.assertRaises(ValueError):
            self.imports.commit(preview)
        self.assertEqual(self.store.summary()['sources'], 0)
        self.assertEqual(self.store.summary()['readings'], 0)

    def test_bound_protocol_point_reports_error_during_preview(self):
        self.store.save_source({'id': 'online', 'device_id': 'MON-1', 'driver_id': 'simulation'})
        self.store.save_point({'id': 'temperature', 'device_id': 'MON-1', 'name': '温度', 'unit': 'degC', 'source_id': 'online'})
        preview = self.imports.preview({'csv': self.csv()})
        self.assertFalse(preview['can_commit'])
        self.assertIn('独立测点', preview['errors'][0]['message'])

    def test_new_point_with_mixed_units_is_rejected_during_preview(self):
        raw = self.csv() + 'AHU-1,2026-10-08T02:01:00Z,温度,20,K\n'
        preview = self.imports.preview({'csv': raw})
        self.assertFalse(preview['can_commit'])
        self.assertIn('单位不一致', preview['errors'][0]['message'])


if __name__ == '__main__':
    unittest.main()
