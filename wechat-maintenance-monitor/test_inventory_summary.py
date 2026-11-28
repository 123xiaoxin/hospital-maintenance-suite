import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from ecm_adapter import ECMUnavailable
from inventory_summary import inventory_summary
import unit_map
from workbench import Workbench


class InventorySummaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Workbench(Path(temp.name) / 'inventory.sqlite3')
        self.addCleanup(self.store.close)
        self.ecm = Mock(enabled=False)

    def register(self, code, status='在用'):
        created = self.store.upsert({
            'revision': self.store.state()['revision'], 'collection': 'devices',
            'record': {'code': code, 'name': code, 'status': status, 'location': '机房'}
        })
        return 'local:' + created['id']

    def save(self, device, unit_type, point, status):
        return unit_map.save_point(self.store, self.ecm,
                                   dict(point, status=status, note='', deviceId=device, type=unit_type))

    def test_empty_inventory_stays_empty_in_a_read_only_transaction(self):
        self.store.db.execute('PRAGMA query_only=ON')
        self.store.db.execute('BEGIN')
        result = inventory_summary(self.store, self.ecm)
        self.assertTrue(self.store.db.in_transaction)
        self.assertEqual(result['devices'], [])
        self.assertEqual(result['totals'], {'devices': 0, 'withFault': 0, 'total': 0,
                                            'normal': 0, 'fault': 0, 'uninspected': 0})
        self.ecm.get.assert_not_called()

    def test_only_active_points_count_and_directory_read_once(self):
        local = self.register('设备一', '维修中')
        unclassified = self.register('设备二')
        external_id = local.removeprefix('local:')
        external = 'ecm:' + external_id
        self.ecm.enabled = True
        self.ecm.get.return_value = {'items': [
            {'id': external_id, 'name': '模拟字样是登记名', 'code': 'E', 'metadata': {'mode': 'production'}},
            {'id': 'simulation-id', 'name': '机组 A', 'metadata': {'mode': 'simulation'}},
        ]}
        unit_map.set_type(self.store, self.ecm, {'deviceId': local, 'type': 'water'})
        mixed = unit_map.set_air(self.store, self.ecm, {'deviceId': local, 'label': '机组', 'connection': 'mixed'})
        base = {p['id']: p for p in mixed['points']}
        for point in ('water-valve-body', 'water-valve-actuator', 'outdoor-damper'):
            self.save(local, 'water', base[point], 'fault')
        self.save(local, 'water', base['fan'], 'normal')
        self.save(local, 'water', {'id': unit_map.OLD_VALVE_ID, 'name': '旧整阀',
                                   'zone': 'water-return', 'kind': 'component'}, 'fault')
        self.save(local, 'water', {'name': '附加压力表', 'zone': 'water-return', 'kind': 'pressure'}, 'normal')
        unit_map.set_air(self.store, self.ecm, {'deviceId': local, 'label': '机组', 'connection': 'return'})
        unit_map.set_cabinet(self.store, self.ecm, {'deviceId': local, 'controller': 'ddc', 'layout': 'combined'})
        dx = unit_map.set_type(self.store, self.ecm, {'deviceId': external, 'type': 'dx'})
        self.save(external, 'dx', next(p for p in dx['points'] if p['id'] == 'dx-coil'), 'fault')

        self.ecm.get.reset_mock()
        self.store.db.execute('PRAGMA query_only=ON')
        before = self.store.db.total_changes
        result = inventory_summary(self.store, self.ecm)
        self.assertFalse(result['ecmUnavailable'])
        self.ecm.get.assert_called_once_with('/devices')
        self.assertEqual(self.store.db.total_changes, before)
        self.assertFalse(self.store.db.in_transaction)
        by_id = {d['id']: d for d in result['devices']}
        self.assertEqual(set(by_id), {local, unclassified, external})
        self.assertEqual(by_id[local], {
            'id': local, 'name': '设备一', 'code': '设备一', 'location': '机房', 'type': 'water',
            'air': {'label': '机组', 'connection': 'return'}, 'cabinet': {'controller': 'ddc', 'layout': 'combined'},
            'source': 'local', 'status': '维修中', 'cached': False, 'offline': False, 'ecmMode': None,
            'total': 13, 'normal': 2, 'fault': 2, 'uninspected': 9
        })
        self.assertEqual(by_id[unclassified]['total'], 0)
        self.assertEqual(by_id[unclassified]['status'], '在用')
        self.assertNotIn('status', by_id[external])
        self.assertEqual(by_id[external]['ecmMode'], 'production')
        self.assertEqual(by_id[external]['total'], 7)
        self.assertEqual(result['totals'], {'devices': 3, 'withFault': 2, 'total': 20,
                                            'normal': 2, 'fault': 3, 'uninspected': 15})

    def test_offline_cache_is_labelled_and_not_confused_with_live_sources(self):
        self.store.db.execute('INSERT INTO unit_map_ecm_devices(id,name,code,location) VALUES(?,?,?,?)', ('ecm:saved', '旧设备', 'A', ''))
        self.store.db.commit()
        self.ecm.enabled = True
        self.ecm.get.side_effect = ECMUnavailable('离线')
        result = inventory_summary(self.store, self.ecm)
        self.assertTrue(result['ecmUnavailable'])
        self.ecm.get.assert_called_once_with('/devices')
        device, = result['devices']
        self.assertNotIn('status', device)
        self.assertEqual((device['source'], device['cached'], device['offline'], device['ecmMode']),
                         ('ecm', True, True, None))
        self.ecm.enabled = False
        self.ecm.get.reset_mock()
        self.assertTrue(inventory_summary(self.store, self.ecm)['devices'][0]['offline'])
        self.ecm.get.assert_not_called()

    def test_classification_survives_offline_and_old_cache_is_reclassified(self):
        self.ecm.enabled = True
        self.ecm.get.return_value = {'items': [{'id':'sim', 'name':'机组', 'code':'S', 'metadata':{'mode':'simulation'}}]}
        unit_map.set_type(self.store, self.ecm, {'deviceId':'ecm:sim', 'type':'water'})
        self.ecm.enabled = False
        self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['devices'], 0)
        self.store.db.execute('UPDATE unit_map_ecm_devices SET mode=NULL')
        self.store.db.commit()
        self.ecm.enabled = True
        unit_map.devices(self.store, self.ecm, refresh_cache=True)
        self.ecm.enabled = False
        self.assertEqual(inventory_summary(self.store, self.ecm)['totals']['devices'], 0)


if __name__ == '__main__':
    unittest.main()
