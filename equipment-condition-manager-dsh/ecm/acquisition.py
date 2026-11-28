"""Small read-only session contract over existing ECM drivers and envelopes.

Capability declarations are evidence boundaries, not field compatibility claims.
No production session is admitted by this laboratory facade.
"""
from copy import deepcopy

from .drivers.base import ConfigurationError
from .opc.model import normalize as normalize_sample


CAPABILITIES = {
    'opc_ua': ('opc_ua', True, 'LOOPBACK_PROTOCOL_TEST', 'NOT_TESTED'),
    'opc_da_mock': ('opc_da_mock', False, 'IN_PROCESS_MOCK', 'BLOCKED'),
    'honeywell_sim': ('honeywell_sim', False, 'IN_PROCESS_SIMULATION', 'BLOCKED'),
    'honeywell_c_bus': ('excel5000_c_bus', False, 'NOT_IMPLEMENTED', 'BLOCKED'),
    'modbus_tcp': ('modbus_tcp', False, 'EXISTING_LOOPBACK_DRIVER', 'NOT_TESTED'),
    'modbus_rtu': ('modbus_rtu', False, 'EXISTING_DRIVER_NO_FIELD_EVIDENCE', 'NOT_TESTED'),
    'bacnet_ip': ('bacnet_ip', False, 'EXISTING_DRIVER_NO_FIELD_EVIDENCE', 'NOT_TESTED'),
}


def capabilities(adapter_id):
    protocol, subscription, evidence, field = CAPABILITIES[adapter_id]
    return {'adapter_id': adapter_id, 'protocol': protocol, 'read': adapter_id != 'honeywell_c_bus',
            'write': False, 'control': False, 'subscribe': subscription,
            'validation_scope': evidence, 'field_status': field,
            'unified_session_enabled': adapter_id in ('opc_ua', 'opc_da_mock', 'honeywell_sim'),
            'production_enabled': False}


class ReadSession:
    """Own a bounded immutable whitelist; normalize without inventing protocol fields."""
    def __init__(self, adapter, points, source_id, protocol, *, stale_seconds=5):
        if protocol not in ('opc_ua', 'opc_da_mock', 'honeywell_sim'):
            raise ConfigurationError('BLOCKED: this session admits only owned laboratory adapters')
        # Import lazily to avoid dependency loading for the no-network simulator.
        from .opc.ua import ReadOnlyUA
        from .opc.da import ReadOnlyDA
        from .honeywell.monitor import HoneywellSimulationDriver
        if type(adapter) is not {'opc_ua': ReadOnlyUA, 'opc_da_mock': ReadOnlyDA,
                                'honeywell_sim': HoneywellSimulationDriver}[protocol]:
            raise ConfigurationError('Adapter and evidence class must match exactly')
        if not points or len(points) > 20 or len({p['id'] for p in points}) != len(points):
            raise ConfigurationError('Require 1..20 unique, explicitly whitelisted points')
        if any(p.get('source_id') != source_id for p in points):
            raise ConfigurationError('Point source differs from session source')
        self._adapter = adapter
        self._points = {p['id']: deepcopy(p) for p in points}
        self.source_id, self.protocol = source_id, protocol
        self.stale_seconds = stale_seconds

    def capabilities(self):
        return capabilities(self.protocol)

    async def connect(self):
        await self._adapter.connect()

    def _select(self, point_ids):
        if (not isinstance(point_ids, list) or not point_ids or len(point_ids) > 20 or
                any(not isinstance(i, str) or i not in self._points for i in point_ids) or
                len(set(point_ids)) != len(point_ids)):
            raise ConfigurationError('Point outside immutable session whitelist')
        return [deepcopy(self._points[i]) for i in point_ids]

    def normalize_sample(self, row):
        point = self._points.get(row.get('point_id'))
        if point is None:
            raise ConfigurationError('Unrequested sample rejected')
        domain = 'SIMULATED_ENGINEERING' if self.protocol == 'honeywell_sim' else 'OPC_RAW_VALUE'
        return normalize_sample(point, row, self.source_id, self.protocol,
                                domain=domain, stale_seconds=self.stale_seconds)

    async def read_points(self, point_ids):
        points = self._select(point_ids)
        rows = await self._adapter.read_points(points)
        if len(rows) != len(points) or {r['point_id'] for r in rows} != set(point_ids):
            raise ConfigurationError('Partial or unexpected adapter batch')
        return [self.normalize_sample(row) for row in rows]

    async def subscribe(self, point_ids, callback, period_ms=1000, queue_size=20):
        if not self.capabilities()['subscribe']:
            raise NotImplementedError('This adapter uses bounded polling, not subscription')
        if not callable(callback):
            raise ConfigurationError('Subscription callback must be callable')
        import inspect
        async def receive(row):
            result = callback(self.normalize_sample(row))
            if inspect.isawaitable(result):
                await result
        return await self._adapter.subscribe(self._select(point_ids), receive, period_ms, queue_size)

    async def health_check(self):
        return dict(await self._adapter.health_check(), **self.capabilities())

    async def disconnect(self):
        await self._adapter.disconnect()
