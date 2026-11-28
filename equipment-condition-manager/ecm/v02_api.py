"""Discovery and topology API additions; existing v1 telemetry routes stay stable."""
import json
from pathlib import Path
from .topology import Topology
from .semantics import point_contract

ROOT = Path(__file__).resolve().parents[1]


def get(handler, path, query, store):
    topology = Topology(store)
    parts = path.strip('/').split('/')
    if path == '/api/v1/local-interfaces':
        handler.send(200, handler.server.discovery.local_interfaces())
    elif path == '/api/v1/discovery/providers':
        handler.send(200, {'items': handler.server.discovery.providers()})
    elif path == '/api/v1/discovery/batches':
        handler.send(200, {'items': topology.discovery_batches()})
    elif path == '/api/v1/discovery/records':
        handler.send(200, {'items': topology.discovery_records(query.get('batch_id'))})
    elif path == '/api/v1/topology':
        handler.send(200, topology.topology())
    elif path == '/api/v1/topology/nodes':
        topology.project_legacy()
        handler.send(200, {'items': topology.nodes(query.get('kind'))})
    elif len(parts) == 5 and parts[:4] == ['api','v1','topology','nodes']:
        topology.project_legacy()
        handler.send(200, detail(handler, store, topology, parts[4]))
    elif path == '/api/v1/topology/relationships':
        handler.send(200, {'items': topology.relationships()})
    elif path == '/api/v1/simulation/status':
        handler.send(200, handler.server.simulation.status(query.get('site_id', 'honeywell-demo')))
    elif path == '/api/v1/engineering/schema':
        handler.send(200, json.loads((ROOT/'schemas'/'engineering-import.schema.json').read_text(encoding='utf-8')))
    elif path == '/api/v1/engineering/example':
        format = query.get('format', 'json')
        if format not in ('json', 'csv'):
            raise ValueError('示例只支持 JSON 或 CSV')
        sample = ROOT/'examples'/'v02'/('symmetre-intermediate.'+format)
        handler.send(200, sample.read_bytes(), 'text/csv; charset=utf-8' if format == 'csv' else 'application/json; charset=utf-8', 'ecm-engineering-example.'+format)
    elif path == '/api/v1/honeywell/templates':
        files = sorted((ROOT/'profiles'/'v02').glob('*.json'))
        handler.send(200, {'items':[json.loads(p.read_text(encoding='utf-8')) for p in files]})
    else:
        return False
    return True


def post(handler, path, body, store):
    topology = Topology(store)
    parts = path.strip('/').split('/')
    if path == '/api/v1/discovery/run':
        provider = body.get('provider_id')
        config = body.get('config', {})
        if not isinstance(config, dict):
            raise ValueError('发现配置必须为对象')
        result = handler.server.discovery.run(provider, config)
        handler.send(200, topology.save_discovery(result))
    elif len(parts) == 6 and parts[:4] == ['api','v1','discovery','batches'] and parts[5] == 'adopt':
        handler.send(200, topology.adopt_batch(parts[4], body))
    elif path == '/api/v1/topology/nodes':
        handler.send(200, topology.save_node(body))
    elif path == '/api/v1/topology/relationships':
        handler.send(200, topology.save_relationship(body))
    elif path in ('/api/v1/simulation/start', '/api/v1/simulation/stop'):
        site_id = body.get('site_id', 'honeywell-demo')
        state = handler.server.simulation.start(site_id) if path.endswith('/start') else handler.server.simulation.stop(site_id)
        with store.transaction():
            store._audit('start' if state['running'] else 'stop', 'simulation', site_id, {'simulation':True})
        handler.send(200, state)
    elif path == '/api/v1/simulation/collect':
        site_id = body.get('site_id', 'honeywell-demo')
        if body.get('authorized') is not True:
            raise ValueError('请明确确认授权此隔离模拟场景采集')
        sources = [s for s in store.sources() if s['driver_id'] == 'simulation_site' and
                   s['config'].get('simulation') is True and s['config'].get('site_id') == site_id and
                   store.device(s['device_id']).get('enabled', True)]
        if not sources:
            raise ValueError('尚无已确认的模拟设备；请先发现、核对并纳入 ECM')
        status = handler.server.collector.status()
        if status['running'] or status['manual_running'] or status['active_elsewhere']:
            raise ValueError('请先停止周期采集，再读取一轮模拟工况')
        with store.transaction():
            for source in sources:
                store.save_source(dict(source, enabled=True, authorized=True))
        handler.server.simulation.start(site_id)
        handler.server.collector.run_once(source_ids={s['id'] for s in sources})
        handler.send(200, {'site_id':site_id,'source_count':len(sources), 'simulation':True,
                           'collector':handler.server.collector.status(), 'summary':store.summary()})
    else:
        return False
    return True


def detail(handler, store, topology, identifier):
    node = topology.node(identifier)
    all_nodes = {n['id']:n for n in topology.nodes()}
    edges = [r for r in topology.relationships() if identifier in (r['source_id'],r['target_id'])]
    related_ids = {r['target_id'] if r['source_id'] == identifier else r['source_id'] for r in edges}
    related = [all_nodes[i] for i in sorted(related_ids) if i in all_nodes]
    confirmed_equipment = {r['target_id'] for r in edges if r['source_id']==identifier and
                           r['relation_type']=='controls' and r['confirmation_status']=='confirmed'}
    equipment = [node] if node['kind']=='equipment' else [n for n in related if n['id'] in confirmed_equipment]
    devices, points, latest = [], [], {}
    for item in equipment:
        if not item.get('device_id'):
            continue
        device = store.device(item['device_id'])
        devices.append(device)
        if node['kind']=='equipment':
            points.extend(store.points(device['id']))
    # Communication/quality cannot be inferred through an unknown controls edge.
    if node['kind']=='controller':
        controller_points = {r['target_id'] for r in edges if r['source_id']==identifier and
                             r['relation_type']=='has_point' and r['confirmation_status']=='confirmed'}
        points.extend(store.point(all_nodes[i]['point_id']) for i in sorted(controller_points)
                      if i in all_nodes and all_nodes[i].get('point_id'))
    if node.get('point_id'):
        point = store.point(node['point_id'])
        if point['id'] not in {p['id'] for p in points}:
            points.append(point)
    for point in points:
        reading = store.latest(point['id'])
        latest[point['id']] = handler.freshness(store, point, reading) if reading else None
    values = [r for r in latest.values() if r]
    online = any(r.get('data_mode') in ('simulation','online') and r.get('quality') in ('good','uncertain') for r in values)
    raw_available = any(r['quality'] == 'good' and r['value'] is not None for r in values)
    valid = any(r and r['quality'] == 'good' and r['value'] is not None and
                point['mapping'].get('semantic_status') == 'VERIFIED' and
                r.get('semantic_status') == 'VERIFIED' and r['mapping_version'] == point['mapping_version']
                for point in points for r in [latest.get(point['id'])])
    points = [point_contract(p) for p in points]
    mode = node.get('mode', 'registered')
    return dict(node, relationships=edges, related_nodes=related, devices=devices, points=points, latest=latest,
                states={'registered':True,'discovered':bool(node.get('provider_id') or mode != 'registered'),
                        'online':online,'condition_valid':valid,'raw_data_available':raw_available,'mode':mode},
                verification_status=node.get('metadata',{}).get('verification_status','simulation_only' if mode == 'simulation' else 'unverified'))
