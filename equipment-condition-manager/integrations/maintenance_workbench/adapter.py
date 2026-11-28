"""Read-only, fail-fast ECM API client for the maintenance workbench."""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler


class ECMUnavailable(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise ECMUnavailable('ECM 不允许重定向')


class ECMAdapter:
    """Only explicitly configured loopback servers and versioned GET routes."""
    def __init__(self, base_url='http://127.0.0.1:8767', enabled=False, timeout=.6):
        if not isinstance(base_url, str):
            raise ValueError('ECM 地址必须是 http://127.0.0.1:端口')
        parsed = urlsplit(base_url)
        if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
            raise ValueError('ECM 地址必须是 http://127.0.0.1:端口')
        if not parsed.port or not 1 <= parsed.port <= 65535:
            raise ValueError('ECM 端口无效')
        self.base_url = base_url.rstrip('/')
        self.enabled = bool(enabled)
        self.timeout = max(.1, min(float(timeout), 2.0))
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def get(self, path, query=None):
        allowed = r'/(health|summary|devices|sources|profiles|drivers|observations|asset-links|collector/status|devices/[^/]+(?:/points)?|points/[^/]+/(?:latest|readings))'
        decoded = unquote(path)
        if not re.fullmatch(allowed, decoded) or any(c in decoded for c in ('?', '#', '\\')) or any(p in ('.', '..') for p in decoded.split('/')):
            raise ValueError('只允许 ECM 只读查询接口')
        if not self.enabled:
            raise ECMUnavailable('ECM 插件尚未启用')
        if getattr(self, 'configuration_error', ''):
            raise ECMUnavailable('ECM 插件配置无效：'+self.configuration_error)
        suffix = '?' + urlencode(query, doseq=True) if query else ''
        safe_path = '/'.join(quote(part, safe='') for part in decoded.split('/'))
        request = Request(self.base_url + '/api/v1' + safe_path + suffix, method='GET', headers={'Accept': 'application/json'})
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(4_000_001)
            if len(raw) > 4_000_000:
                raise ECMUnavailable('ECM 响应过大')
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ECMUnavailable('ECM 响应格式无效')
            return result
        except (URLError, HTTPError, OSError, ValueError) as error:
            raise ECMUnavailable('设备工况服务暂不可用，请启动或检查 ECM 服务') from error

    def status(self):
        result = {'enabled': self.enabled, 'online': False, 'service_url': self.base_url, 'read_only': True}
        if not self.enabled:
            return dict(result, message='ECM 插件未启用，正在使用保留的现场功能')
        try:
            health = self.get('/health')
            if health.get('application') != 'equipment-condition-manager' or not health.get('ok'):
                raise ECMUnavailable('ECM 健康检查未通过')
            return dict(result, online=True, version=health.get('version', ''), message='ECM 已连接 · 只读查询')
        except ECMUnavailable as error:
            return dict(result, message=str(error))

    def field(self, device_id='', point='', hours=24):
        """Map API data to the retained workbench chart shape without copying it."""
        try:
            devices = self.get('/devices')['items']
            links = self.get('/asset-links').get('items', [])
            assets = {r['device_id']: r.get('external_asset_id', r.get('asset_id', '')) for r in links if r.get('external_system',r.get('system')) in ('maintenance-workbench', 'maintenance_workbench', 'wechat-maintenance-workbench')}
            device_id = device_id if any(d['id'] == device_id for d in devices) else (devices[0]['id'] if devices else '')
            points = self.get('/devices/' + quote(device_id, safe='') + '/points')['items'] if device_id else []
            selected = next((p for p in points if p['id'] == point), points[0] if points else None)
            rows, total, latest = [], 0, None
            if selected:
                latest = self.get('/points/' + quote(selected['id'], safe='') + '/latest').get('reading')
                query = {'limit': 800, 'downsample': 800}
                if hours and latest:
                    cutoff = datetime.fromisoformat(latest['observed_at'].replace('Z', '+00:00')) - timedelta(hours=hours)
                    query['start'] = cutoff.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
                history = self.get('/points/' + quote(selected['id'], safe='') + '/readings', query)
                rows, total = history.get('items', []), history.get('total', 0)
            observations = self.get('/observations').get('items', [])
            return {'mode': 'real', 'ecm': True, 'serviceUnavailable': False, 'devices': devices,
                    'deviceId': device_id, 'point': selected['id'] if selected else '',
                    'points': [p['id'] for p in points], 'pointNames': {p['id']: p['name'] for p in points},
                    'samples': [dict(r, timestamp=r['observed_at']) for r in rows], 'count': total,
                    'total': total, 'latest': latest,
                    'notes': [dict(r, deviceId=assets.get(r['device_id'], ''), createdAt=r.get('created_at', ''),
                                   resolvedAt=r.get('resolved_at', ''), externalDeviceId=r['device_id']) for r in observations],
                    'settings': {'method': 'api', 'software': 'ECM', 'controller': '', 'notes': '所有写入在 ECM 独立界面完成'}}
        except (ECMUnavailable, KeyError, TypeError, ValueError) as error:
            return {'mode': 'real', 'ecm': True, 'serviceUnavailable': True, 'error': str(error), 'devices': [],
                    'deviceId': '', 'point': '', 'points': [], 'samples': [], 'count': 0, 'total': 0, 'notes': [], 'settings': {}}
