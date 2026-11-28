"""Bounded UA Read/Subscribe API on certificate-pinned owned loopback fixtures."""
import asyncio
import inspect
from datetime import timezone

from ..drivers.opc_ua import OPCUADriver, _library, node_id, ua_sample
from ..drivers.base import ConfigurationError, DriverError


def wire_sample(point,data_value):
    row=ua_sample(dict(point,mapping={}),data_value)
    for field,attribute in (('source_timestamp','SourceTimestamp'),('server_timestamp','ServerTimestamp')):
        value=getattr(data_value,attribute)
        if value is not None:
            if value.tzinfo is None:value=value.replace(tzinfo=timezone.utc)
            row[field]=value.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')
    return row


def safe_node(value):
    identity = node_id(value)
    lowered = identity.casefold()
    if any(token in lowered for token in ('_system', '_internal', 'kepware', 'restart', 'shutdown',
                                          'startdevice', 'stopdevice', 'write', 'control')):
        raise ConfigurationError('System/control Item IDs are forbidden')
    if ';s=ECM.' not in identity or identity.startswith('ns=0;'):
        raise ConfigurationError('Only explicitly owned ECM lab variables are allowed')
    return identity


class ReadOnlyUA(OPCUADriver):
    version = '0.3.0'

    def __init__(self, config):
        if config.get('laboratory_owned') is not True:
            raise ConfigurationError('Requires an independently owned local test server')
        super().__init__(config)
        if self.security_policy != 'Basic256Sha256' or self.security_mode != 'SignAndEncrypt':
            raise ConfigurationError('v0.3 requires pinned Basic256Sha256/SignAndEncrypt')
        for identity in self.confirmed_node_ids:
            safe_node(identity)
        self._subscription = None
        self._callbacks = set()
        self.dropped_notifications = 0

    def _points(self, points):
        if not isinstance(points, list) or not 1 <= len(points) <= 20:
            raise ConfigurationError('Only 1..20 whitelisted test points per batch')
        values = []
        for point in points:
            identity = safe_node(point.get('mapping',{}).get('node_id'))
            if identity not in self.confirmed_node_ids:
                raise ConfigurationError('NodeId outside confirmed whitelist')
            values.append(identity)
        if len(values) != len(set(values)):
            raise ConfigurationError('Duplicate monitored NodeIds')
        return values

    async def read_points(self, points):
        identities = self._points(points)
        if not self.connected or self._client is None:
            raise DriverError('OPC UA is disconnected')
        async with self._lock:
            ua = _library().ua
            params = ua.ReadParameters()
            params.TimestampsToReturn = ua.TimestampsToReturn.Both
            params.MaxAge = 0
            params.NodesToRead = [ua.ReadValueId(NodeId=ua.NodeId.from_string(i), AttributeId=ua.AttributeIds.Value) for i in identities]
            try:
                async with asyncio.timeout(self.timeout):
                    values = await self._client.uaclient.read(params)
            except (Exception, asyncio.CancelledError):
                # A timed-out Read can still occupy the old server session.
                # Release it before allowing the caller to reconnect.
                await self.disconnect()
                raise
            if len(values) != len(points):
                raise DriverError('Partial batch response')
            return [wire_sample(point,value) for point,value in zip(points,values)]

    async def subscribe(self, points, callback, period_ms=1000, queue_size=20):
        identities = self._points(points)
        if type(period_ms) not in (int,float) or not 200 <= period_ms <= 10_000:
            raise ConfigurationError('Publishing period must be 200..10000 ms')
        if type(queue_size) is not int or not 1 <= queue_size <= 100 or not callable(callback):
            raise ConfigurationError('Bounded callback queue required')
        if not self.connected or self._client is None:
            raise DriverError('OPC UA is disconnected')
        if self._subscription is not None:
            raise ConfigurationError('Only one controlled subscription per session')
        lookup = dict(zip(identities,points))
        owner = self
        class Handler:
            def status_change_notification(self,status):
                owner.last_error=str(status)
            async def datachange_notification(self, node, value, data):
                point = lookup.get(node.nodeid.to_string())
                if point is None or not owner.connected:
                    return
                task = asyncio.current_task()
                owner._callbacks.add(task)
                try:
                    row = wire_sample(point,data.monitored_item.Value)
                    result = callback(row)
                    if inspect.isawaitable(result):
                        await result
                except asyncio.QueueFull:
                    owner.dropped_notifications+=1
                finally:
                    owner._callbacks.discard(task)
        ua = _library().ua
        async with asyncio.timeout(self.timeout):
            sub = await self._client.create_subscription(period_ms,Handler(),queue_maxsize=queue_size)
            self._subscription = sub
            # Trigger on timestamp as well as status/value; never an unbounded event subscription.
            trigger = ua.DataChangeFilter(Trigger=ua.DataChangeTrigger.StatusValueTimestamp,
                                         DeadbandType=ua.DeadbandType.None_, DeadbandValue=0)
            requests=[]
            for handle,identity in enumerate(identities,1001):
                item=ua.MonitoredItemCreateRequest()
                item.ItemToMonitor=ua.ReadValueId(NodeId=ua.NodeId.from_string(identity),AttributeId=ua.AttributeIds.Value)
                item.MonitoringMode=ua.MonitoringMode.Reporting
                item.RequestedParameters=ua.MonitoringParameters(ClientHandle=handle,
                    SamplingInterval=period_ms,Filter=trigger,QueueSize=queue_size,DiscardOldest=True)
                requests.append(item)
            handles=await sub.create_monitored_items(requests)
            for handle in handles:
                if isinstance(handle,ua.StatusCode):handle.check()
        return {'items': len(points), 'period_ms': period_ms, 'queue_size': queue_size, 'read_only': True}

    async def unsubscribe(self):
        sub,self._subscription = self._subscription,None
        if sub is not None:
            try:
                async with asyncio.timeout(min(1,self.timeout)):
                    await sub.delete()
            except Exception:
                pass
            for name in ('_dispatch_task','_consumer_task'):
                task=getattr(sub,name,None)
                if task is not None and task is not asyncio.current_task() and not task.done():
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
        tasks=[task for task in self._callbacks if task is not asyncio.current_task()]
        for task in tasks:task.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)

    async def disconnect(self):
        await self.unsubscribe()
        await super().disconnect()
