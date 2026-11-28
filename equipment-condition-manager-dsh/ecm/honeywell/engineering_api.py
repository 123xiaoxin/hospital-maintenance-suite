"""Local evidence review. Preview is memory-only; commits require an isolated lab."""
import secrets
import threading
import time

from .runtime import isolated_path
from ..opc.persistence import read_store


PREFIX = '/api/v1/honeywell-engineering'


def allowed(server):
    if server.config.get('honeywell_engineering') is not True:
        raise ValueError('请使用 Honeywell H2 隔离工程入口；此服务未开放工程提交')
    isolated_path(server.db_path)


def get(handler, path, query):
    if not path.startswith(PREFIX+'/'):
        return False
    from .engineering import Engineering
    allowed(handler.server)
    parts = path[len(PREFIX):].strip('/').split('/')
    with read_store(handler.server.db_path) as store:
        service = Engineering(store)
        if parts == ['projects']:
            result = {'items': service.projects()}
        elif len(parts) == 3 and parts[0] == 'projects' and parts[2] == 'tree':
            result = service.tree(parts[1])
        elif len(parts) == 3 and parts[0] == 'projects' and parts[2] == 'points':
            result = {'items': service.points(parts[1], query.get('display_id'))}
        elif len(parts) == 4 and parts[0] == 'projects' and parts[2] == 'points':
            result = service.point(parts[1], parts[3])
        else:
            return False
    handler.send(200, result)
    return True


def post(handler, path, body):
    if not path.startswith(PREFIX+'/'):
        return False
    from .engineering import Engineering, parse_catalog
    from ..storage import Store
    allowed(handler.server)
    server = handler.server
    parts = path[len(PREFIX):].strip('/').split('/')
    if parts == ['import', 'preview']:
        parsed = parse_catalog(body)
        key = secrets.token_urlsafe(24)
        with server.honeywell_engineering_lock:
            now = time.monotonic()
            for old, item in list(server.honeywell_engineering_previews.items()):
                if now-item['created_at'] > 1800:
                    del server.honeywell_engineering_previews[old]
            while len(server.honeywell_engineering_previews) >= 4:
                del server.honeywell_engineering_previews[next(iter(server.honeywell_engineering_previews))]
            server.honeywell_engineering_previews[key] = {'parsed': parsed, 'created_at': now}
        handler.send(200, {'preview_id': key, 'canonical_sha256': parsed['canonical_sha256'],
                           'source_key': parsed['source_key'], 'statistics': parsed['statistics'],
                           'source_version': parsed['source_version'],
                           'evidence_examples': [d['bindings'][0] for d in parsed['displays'] if d['bindings']][:3],
                           'database_modified': False, 'physical_identity_status': 'UNVERIFIED',
                           'sample_origin': 'NO_SAMPLES'})
        return True
    if parts == ['import', 'commit']:
        if body.get('confirm') is not True:
            raise ValueError('请核对来源和预览，明确确认只提交离线工程资产')
        with server.honeywell_engineering_lock:
            cached = server.honeywell_engineering_previews.get(body.get('preview_id'))
            if not cached or time.monotonic()-cached['created_at'] > 1800:
                raise ValueError('预览已过期，请重新预览')
            parsed = cached['parsed']
            if body.get('expected_sha256') != parsed['canonical_sha256']:
                raise ValueError('提交摘要与预览不符')
        with Store(server.db_path) as store:
            result = Engineering(store).commit(parsed, True)
    elif len(parts) == 3 and parts[0] == 'projects' and parts[2] == 'links':
        with Store(server.db_path) as store:
            result = Engineering(store).review_link(parts[1], body)
    else:
        return False
    handler.send(200, result)
    return True


def initialize(server):
    server.honeywell_engineering_lock = threading.Lock()
    server.honeywell_engineering_previews = {}
