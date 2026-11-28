"""Transactional import batches and safe, explicit simulation ownership."""
import json
from ..honeywell.simulation import site_identity
from ..storage import boolean, json_text, required_text, utc_now
from ..topology import Topology


class Imports:
    def __init__(self, store):
        self.store = store

    def preview(self, adapter_id, config):
        from ..adapters import AdapterRegistry
        result = AdapterRegistry().create(adapter_id, config).import_file()
        with self.store.transaction():
            batch = Topology(self.store).save_discovery(result)
            proof = result['raw_evidence']
            identifier = batch['batch_id']
            stats = {'records': len(result['records']), 'points': len(result['points']),
                     'relationships': len(result['relationships']), 'samples': len(result['samples'])}
            self.store.db.execute('INSERT INTO source_imports VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (identifier, identifier, adapter_id,
                 required_text(config.get('file_name', config.get('filename', '')), '文件名', required=False, maximum=500),
                 proof.get('content_sha256', proof.get('content_hash', '')), proof.get('encoding', 'utf-8'),
                 str(config.get('source_version', 'unknown'))[:200], 'PREVIEW', json_text(stats),
                 json_text(proof.get('warnings', [])), utc_now()))
        return dict(batch, import_id=identifier, adapter_id=adapter_id,
                    warnings=proof.get('warnings', []), errors=proof.get('errors', []), statistics=stats)

    def commit(self, body):
        batch_id = required_text(body.get('batch_id', ''), '导入批次', maximum=200)
        row = self.store.db.execute('SELECT * FROM source_imports WHERE batch_id=?', (batch_id,)).fetchone()
        if row is None:
            raise KeyError(batch_id)
        with self.store.transaction():
            result = Topology(self.store).adopt_batch(batch_id, body)
            self.store.db.execute('UPDATE source_imports SET status=? WHERE batch_id=?', ('COMMITTED', batch_id))
            self.store._audit('commit_import', 'source_import', batch_id, result)
        return result

    def list(self):
        rows = self.store.db.execute('SELECT * FROM source_imports ORDER BY created_at DESC,id DESC')
        return [dict(row, stats=json.loads(row['stats']), warnings=json.loads(row['warnings'])) for row in rows]


def attach_import(store, body):
    """Map uploaded tags to in-process simulation only; never to real endpoints."""
    if body.get('authorized') is not True:
        raise ValueError('请明确授权仅本机内存模拟数据源')
    site = site_identity(body.get('site_id', 'siemens-demo'))
    batch_id = required_text(body.get('batch_id', ''), '批次', maximum=200)
    row = store.db.execute('SELECT * FROM discovery_batches WHERE id=?', (batch_id,)).fetchone()
    if row is None or not row['adopted_at']:
        raise ValueError('请先审核并纳入此离线导入批次')
    result = json.loads(row['adoption_result'])
    if row['mode'] != 'offline':
        raise ValueError('此操作只用于已审核离线 Tag 的隔离模拟')
    with store.transaction():
        for identifier in result['source_ids']:
            source = store.source(identifier)
            if source['driver_id'] not in ('csv', 'simulation_site'):
                raise ValueError('不能替换工业通信数据源')
            config = dict(source['config'], simulation=True, scenario='imported_tags', site_id=site,
                          equipment_id=source['device_id'], import_batch_id=batch_id)
            store.save_source(dict(source, driver_id='simulation_site', config=config, authorized=True, enabled=True))
        store._audit('attach_local_simulation', 'source_import', batch_id, {'site_id': site, 'production': False})
    return {'site_id': site, 'source_ids': result['source_ids'], 'simulation': True}


def reset_simulation(store, body, collector):
    if body.get('confirm') is not True:
        raise ValueError('清理需要明确 confirm=true，且仅删除指定模拟现场')
    site = site_identity(body.get('site_id', ''))
    status = collector.status()
    if status['running'] or status['manual_running'] or status['active_elsewhere']:
        raise ValueError('请先停止采集器')
    sources = [s for s in store.sources() if s['driver_id'] == 'simulation_site' and
               s['config'].get('simulation') is True and s['config'].get('site_id') == site]
    devices = {s['device_id'] for s in sources}
    if any(s['device_id'] in devices and s not in sources for s in store.sources()):
        raise ValueError('设备还有其他来源，不能清理其模拟档案')
    if any(d in devices for d in [r['device_id'] for r in store.observations() + store.asset_links()]):
        raise ValueError('模拟设备已有观察或外部资产关联，清理被拒绝')
    if any(row[0] in devices for row in store.db.execute('SELECT device_id FROM validation_records')):
        raise ValueError('模拟设备已有验证记录，清理被拒绝')
    topology = Topology(store)
    namespaces = {n['source_key'] for n in topology.nodes() if n['device_id'] in devices}
    owned = [n for n in topology.nodes() if n['source_key'] in namespaces]
    nodes = {n['id'] for n in owned}
    if any((r['source_id'] in nodes) != (r['target_id'] in nodes) for r in topology.relationships()):
        raise ValueError('模拟场景与其他档案有跨来源关系，清理被拒绝')
    if any(n.get('device_id') and n['device_id'] not in devices for n in owned):
        raise ValueError('命名空间含非本场景设备，清理被拒绝')
    counts = {'devices': len(devices), 'sources': len(sources), 'points': 0, 'readings': 0, 'nodes': len(nodes)}
    with store.transaction():
        for namespace in namespaces:
            batch_ids = [r[0] for r in store.db.execute('SELECT id FROM discovery_batches WHERE source_key=?', (namespace,))]
            for batch_id in batch_ids:
                store.db.execute('DELETE FROM source_imports WHERE batch_id=?', (batch_id,))
                store.db.execute('DELETE FROM discovery_records WHERE batch_id=?', (batch_id,))
                store.db.execute('DELETE FROM discovery_batches WHERE id=?', (batch_id,))
        for identifier in nodes:
            store.db.execute('DELETE FROM topology_relationships WHERE source_id=? OR target_id=?', (identifier, identifier))
        for identifier in nodes:
            store.db.execute('DELETE FROM topology_nodes WHERE id=?', (identifier,))
        for device in devices:
            for point in store.points(device):
                counts['points'] += 1
                counts['readings'] += store.db.execute('SELECT COUNT(*) FROM readings WHERE point_id=?', (point['id'],)).fetchone()[0]
                store.db.execute('DELETE FROM readings WHERE point_id=?', (point['id'],))
                store.db.execute('DELETE FROM point_semantics WHERE point_id=?', (point['id'],))
                store.db.execute('DELETE FROM point_mappings WHERE point_id=?', (point['id'],))
                store.db.execute('DELETE FROM measurement_points WHERE id=?', (point['id'],))
            for source in [s for s in sources if s['device_id'] == device]:
                store.db.execute('DELETE FROM collection_runs WHERE source_id=?', (source['id'],))
                store.db.execute('DELETE FROM data_sources WHERE id=?', (source['id'],))
            store.db.execute('DELETE FROM monitoring_devices WHERE id=?', (device,))
        store.db.execute('DELETE FROM ecm_simulation_runtime WHERE site_id=?', (site,))
        store._audit('reset_simulation', 'simulation', site, counts)
    return dict(counts, site_id=site, only_simulation=True)
