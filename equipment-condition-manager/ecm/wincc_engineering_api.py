"""Local review API; engineering preview deliberately never opens a Store."""
import secrets
import time

from .wincc_engineering import Engineering, parse_mapping


def preview(server, body):
    parsed = parse_mapping(body)
    identifier = secrets.token_urlsafe(24)
    with server.wincc_preview_lock:
        now = time.monotonic()
        for key, value in list(server.wincc_previews.items()):
            if now - value['created_at'] > 1800:
                del server.wincc_previews[key]
        while len(server.wincc_previews) >= 8:
            del server.wincc_previews[next(iter(server.wincc_previews))]
        server.wincc_previews[identifier] = {'parsed': parsed, 'created_at': now}
    return {'preview_id': identifier, 'canonical_sha256': parsed['canonical_sha256'],
            'upload_sha256': parsed['upload_sha256'], 'source_key': parsed['source_key'],
            'statistics': parsed['statistics'], 'warnings': parsed['warnings'],
            'variables': [{'mapping_id': r['mapping_id'], 'variable_name': r['wincc_variable_name'],
                           'group': r['wincc_group'], 'item': r['opc_item_id_raw'],
                           'business_names': r['business_names'],
                           'type_config': parsed['type_configs'][r['mapping_id']]} for r in parsed['rows'][:20]],
            'database_modified': False, 'physical_identity_status': 'UNVERIFIED'}


def get(handler, path, query, store):
    parts = path.strip('/').split('/')
    if path == '/api/v1/wincc/projects':
        handler.send(200, {'items': Engineering(store).projects()})
    elif len(parts) >= 6 and parts[:4] == ['api', 'v1', 'wincc', 'projects']:
        service, project_id = Engineering(store), parts[4]
        if len(parts) == 6 and parts[5] == 'tree':
            handler.send(200, service.tree(project_id))
        elif len(parts) == 6 and parts[5] == 'variables':
            runtime=getattr(handler.server,'opc_runtime',None)
            handler.send(200, {'items': service.variables(project_id,query.get('object_id'),runtime.status() if runtime else None)})
        elif len(parts) == 7 and parts[5] == 'variables':
            value=service.variable(project_id,parts[6])
            if value['latest']:value['latest']=handler.freshness(store,value['point'],value['latest'])
            handler.send(200,value)
        else:
            return False
    else:
        return False
    return True


def post(handler, path, body, store):
    parts = path.strip('/').split('/')
    service = Engineering(store)
    if path == '/api/v1/wincc/import/commit':
        if body.get('confirm') is not True:
            raise ValueError('请勾选并明确确认离线配置提交')
        with handler.server.wincc_preview_lock:
            cached = handler.server.wincc_previews.get(body.get('preview_id', ''))
            if not cached or time.monotonic()-cached['created_at'] > 1800:
                raise ValueError('预览已失效或服务已重启，请重新预览')
            parsed = cached['parsed']
            if body.get('expected_sha256') != parsed['canonical_sha256']:
                raise ValueError('提交摘要与预览不同，请重新核对')
        handler.send(200, service.commit(parsed, body['confirm']))
    elif len(parts) == 6 and parts[:4] == ['api', 'v1', 'wincc', 'projects']:
        if parts[5] == 'rollback':
            handler.send(200, service.rollback(parts[4], body.get('confirm')))
        elif parts[5] == 'links':
            handler.send(200, service.review_link(parts[4], body))
        else:
            return False
    else:
        return False
    return True
