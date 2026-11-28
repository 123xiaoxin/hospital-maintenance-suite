"""Loopback-only lab management and readonly telemetry; no generic OPC writes."""
from .persistence import read_store
from ..semantics import reading_contract


def get(handler,path,query):
    if not path.startswith('/api/v1/opc-lab/'):
        return False
    runtime=handler.server.opc_runtime
    if path=='/api/v1/opc-lab/status':
        handler.send(200,runtime.status() if runtime else {'enabled':False,'state':'NOT_CONFIGURED',
                     'production_enabled':False,'read_only':True,'message':'Use the independent v0.3 laboratory copy'})
    elif path=='/api/v1/opc-lab/points':
        if not runtime:raise ValueError('OPC laboratory not configured in this independent service')
        handler.send(200,runtime.view())
    elif path=='/api/v1/opc-lab/history':
        if not runtime:raise ValueError('OPC laboratory not configured')
        point_id=query.get('point_id')
        if point_id not in {p['id'] for p in runtime.points}:raise ValueError('Point outside LAB-UNIT laboratory whitelist')
        limit=int(query.get('limit',200))
        if not 1<=limit<=500:raise ValueError('History limit must be 1..500')
        with read_store(handler.server.db_path) as store:
            filters={'quality':query.get('quality'),'start':query.get('start'),'end':query.get('end')}
            total=store.readings(point_id,limit=1,**filters)['total']
            offset=int(query['offset']) if 'offset' in query else max(0,total-limit)
            result=store.readings(point_id,limit=limit,offset=offset,**filters)
            result['items']=[reading_contract(store,row) for row in result['items']]
            result.update(data_origin='SIMULATED',semantic_status='UNVERIFIED')
        handler.send(200,result)
    else:return False
    return True


def post(handler,path,body):
    if not path.startswith('/api/v1/opc-lab/'):
        return False
    runtime=handler.server.opc_runtime
    if not runtime:raise ValueError('OPC laboratory is not configured; formal databases cannot be activated here')
    allowed={'start':{'confirm','mode'},'stop':set(),'scenario':{'scenario'}}
    action=path.rsplit('/',1)[-1]
    if action not in allowed:raise ValueError('Only owned lab start/stop/scenario; OPC Write/Call/control forbidden')
    if set(body)-allowed[action]:raise ValueError('Endpoint, arbitrary NodeId, Write and production targets are not accepted')
    if action=='start':handler.send(200,runtime.start(body.get('confirm'),body.get('mode','subscription')))
    elif action=='stop':handler.send(200,runtime.stop())
    else:handler.send(200,runtime.scenario(body.get('scenario')))
    return True
