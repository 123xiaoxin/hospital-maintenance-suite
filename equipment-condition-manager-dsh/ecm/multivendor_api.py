"""Vendor import, human semantics, laboratory OPC and read-only inventory API."""
import asyncio
import json
from pathlib import Path
from .multivendor.service import Imports, attach_import, reset_simulation
from .semantics import Semantics, point_contract
from .topology import Topology

ROOT = Path(__file__).resolve().parents[1]


def page(items, query):
    number, size = int(query.get('page', 1)), int(query.get('page_size', 100))
    if number < 1 or not 1 <= size <= 500:
        raise ValueError('分页范围无效')
    start = (number - 1) * size
    return {'items': items[start:start + size], 'total': len(items), 'page': number, 'page_size': size}


def get(handler, path, query, store):
    parts = path.strip('/').split('/')
    if path == '/api/v1/adapters':
        from .adapters import AdapterRegistry
        handler.send(200, {'items': AdapterRegistry().list()})
    elif path == '/api/v1/sources/imports':
        handler.send(200, page(Imports(store).list(), query))
    elif path == '/api/v1/audits':
        rows = [dict(row) for row in store.db.execute('SELECT * FROM audit_log ORDER BY id DESC')]
        for row in rows:
            row['payload'] = json.loads(row['payload'])
        handler.send(200, page(rows, query))
    elif path in ('/api/v1/gateways', '/api/v1/controllers', '/api/v1/equipments'):
        kind = {'gateways': 'gateway', 'controllers': 'controller', 'equipments': 'equipment'}[parts[-1]]
        handler.send(200, page(Topology(store).nodes(kind), query))
    elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'equipments'] and parts[4] in ('points', 'relationships'):
        node = Topology(store).node(parts[3])
        if node['kind'] != 'equipment':
            raise ValueError('不是被监测设备')
        if parts[4] == 'points':
            items = [point_contract(p) for p in store.points(node['device_id'])] if node['device_id'] else []
        else:
            items = [r for r in Topology(store).relationships() if node['id'] in (r['source_id'], r['target_id'])]
        handler.send(200, page(items, query))
    elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'points'] and parts[4] == 'semantics':
        handler.send(200, {'point': point_contract(store.point(parts[3])), 'items': Semantics(store).history(parts[3])})
    elif path == '/api/v1/multivendor/example':
        adapter = query.get('adapter_id', 'kepware_csv')
        filenames = {'kepware_csv': 'kepware-simulated.csv', 'wincc_csv': 'wincc-simulated.csv'}
        if adapter not in filenames:
            raise ValueError('未知示例适配器')
        file = ROOT / 'examples/multivendor' / filenames[adapter]
        handler.send(200, file.read_bytes(), 'text/csv; charset=utf-8', file.name)
    else:
        return False
    return True


def post(handler, path, body, store):
    parts = path.strip('/').split('/')
    if path == '/api/v1/sources/imports/preview':
        handler.send(200, Imports(store).preview(body.get('adapter_id'), body.get('config', {})))
    elif path == '/api/v1/sources/imports/commit':
        handler.send(200, Imports(store).commit(body))
    elif len(parts) == 5 and parts[:3] == ['api', 'v1', 'points'] and parts[4] == 'semantics':
        handler.send(200, Semantics(store).bind(parts[3], body))
    elif path == '/api/v1/simulation/attach-import':
        collector = handler.server.collector.status()
        if collector['running'] or collector['manual_running'] or collector['active_elsewhere']:
            raise ValueError('附加模拟来源前请先停止采集器')
        state = attach_import(store, body)
        handler.server.simulation.start(state['site_id'])
        handler.send(200, state)
    elif path == '/api/v1/simulation/reset':
        handler.send(200, reset_simulation(store, body, handler.server.collector))
    elif path == '/api/v1/opc/browse':
        source = store.source(body.get('source_id', ''))
        if source['driver_id'] != 'opc_ua' or not source['enabled'] or not source['authorized']:
            raise ValueError('只允许已授权启用的本机 OPC UA 实验来源')
        from .adapters import AdapterRegistry
        driver = AdapterRegistry().create('opc_ua', handler.driver_config('opc_ua', source['config'], True),
                                          handler.server.collector.registry)
        async def browse():
            try:
                await driver.connect()
                return await driver.discover(body.get('root_node_id'), int(body.get('max_depth', 2)), int(body.get('max_nodes', 100)))
            finally:
                await driver.disconnect()
        result = asyncio.run(asyncio.wait_for(browse(), min(30, source['timeout_seconds'] * 3)))
        handler.send(200, result if isinstance(result, dict) else {'items': result})
    else:
        return False
    return True
