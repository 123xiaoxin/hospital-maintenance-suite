"""Loopback laboratory management; no arbitrary endpoint or directory access over HTTP."""
from ..acquisition import CAPABILITIES, capabilities
from ..opc.persistence import read_store
from ..semantics import reading_contract


def get(handler, path, query):
    if path == '/api/v1/acquisition/capabilities':
        handler.send(200, {'items': [capabilities(i) for i in CAPABILITIES]})
        return True
    if not path.startswith('/api/v1/honeywell-lab/'):
        return False
    runtime = handler.server.honeywell_runtime
    if path.endswith('/status'):
        handler.send(200, runtime.status() if runtime else dict(capabilities('honeywell_sim'),
                     enabled=False, state='NOT_CONFIGURED'))
    elif path == '/api/v1/honeywell-lab/points':
        if not runtime:
            raise ValueError('Use the isolated Honeywell laboratory entry')
        handler.send(200, runtime.view())
    elif path == '/api/v1/honeywell-lab/history':
        if not runtime or query.get('point_id') not in {p['id'] for p in runtime.points}:
            raise ValueError('Point outside Honeywell laboratory whitelist')
        limit = int(query.get('limit', 200))
        if not 1 <= limit <= 500:
            raise ValueError('History limit must be 1..500')
        with read_store(handler.server.db_path) as store:
            filters = {k: query.get(k) for k in ('start', 'end', 'quality')}
            total = store.readings(query['point_id'], limit=1, **filters)['total']
            offset = int(query['offset']) if 'offset' in query else max(0, total-limit)
            result = store.readings(query['point_id'], limit=limit, offset=offset, **filters)
            result['items'] = [reading_contract(store, row) for row in result['items']]
            result.update(data_origin='SIMULATED', protocol='honeywell_sim')
        handler.send(200, result)
    else:
        return False
    return True


def post(handler, path, body):
    if not path.startswith('/api/v1/honeywell-lab/'):
        return False
    runtime = handler.server.honeywell_runtime
    if not runtime:
        raise ValueError('Laboratory is not configured; no production database activation')
    action = path.rsplit('/', 1)[-1]
    allowed = {'start': {'confirm'}, 'stop': set(), 'scenario': {'scenario'}}
    if action not in allowed or set(body)-allowed[action]:
        raise ValueError('Only local simulation management; Write/control/addresses are forbidden')
    if action == 'start':
        result = runtime.start(body.get('confirm'))
    elif action == 'stop':
        result = runtime.stop()
    else:
        result = runtime.scenario(body.get('scenario'))
    handler.send(200, result)
    return True
