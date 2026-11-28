"""Known-address BACnet/IP ReadProperty adapter with optional BACpypes3."""
import asyncio
import inspect
import math
import functools
from argparse import Namespace
from .base import DeviceDriver, ConfigurationError, DependencyError, DriverError, endpoint, integer, number, sample

OBJECT_TYPES = ('analog-input', 'analog-value', 'binary-input', 'binary-value',
                'multi-state-input', 'multi-state-value')
UNITS = {'degrees-celsius': 'degC', 'degreesCelsius': 'degC', 'degrees-fahrenheit': 'degF',
         'pascals': 'Pa', 'kilopascals': 'kPa', 'percent': '%', 'hertz': 'Hz',
         'no-units': '', 'noUnits': ''}


def validate_bacnet_mapping(mapping):
    if not isinstance(mapping, dict):
        raise ConfigurationError('BACnet mapping must be an object')
    object_type = mapping.get('object_type')
    # Custom numeric vendor object types require an installed vendor extension.
    if object_type not in OBJECT_TYPES:
        if not (type(object_type) is int and 128 <= object_type <= 1023):
            raise ConfigurationError('unsupported BACnet object_type')
    instance = integer(mapping.get('object_instance'), 'object_instance', 0, 4194303)
    if mapping.get('property', 'presentValue') not in ('presentValue', 'present-value'):
        raise ConfigurationError('ECM scalar points read presentValue only')
    if 'read_quality' in mapping and type(mapping['read_quality']) is not bool:
        raise ConfigurationError('read_quality must be a boolean')
    number(mapping.get('scale', 1), 'scale')
    number(mapping.get('offset', 0), 'offset')
    return f'{object_type},{instance}'


def quality_from_metadata(flags=None, reliability=None, complete=True):
    if not complete:
        return 'uncertain'
    if flags is None or reliability is None:
        return 'uncertain'
    try:
        flags = list(flags)
    except TypeError:
        return 'uncertain'
    if len(flags) != 4:
        return 'uncertain'
    reliable = reliability in (0, 'noFaultDetected', 'no-fault-detected')
    if flags[1] or flags[3] or not reliable:
        return 'bad'
    if flags[0] or flags[2]:
        return 'uncertain'
    return 'good'


def make_application(config, target):
    """Build a real library application with an outbound APDU allowlist."""
    try:
        from bacpypes3.app import Application, DeviceInfo, DeviceInfoCache
        from bacpypes3.apdu import ReadPropertyRequest, ErrorRejectAbortNack
        from bacpypes3.pdu import Address
    except ImportError as exc:
        raise DependencyError('BACnet/IP requires bacpypes3==0.0.107') from exc
    allowed_address = Address(target)

    class ReadOnlyApplication(Application):
        _startup_disabled = True

        def request(self, apdu):
            if not isinstance(apdu, ReadPropertyRequest) or apdu.pduDestination != allowed_address:
                raise DriverError('only ReadProperty to the configured BACnet address is permitted')
            return super().request(apdu)

        async def indication(self, apdu):
            # The collector is a client: it does not serve device writes or discovery.
            return None

    args = Namespace(address=config['local_address'], instance=config.get('local_device_id', 4190000),
        name='ECM read-only client', vendoridentifier=999, network=None, foreign=None, ttl=0, bbmd=None)
    cache = DeviceInfoCache()
    if 'device_instance' in config:
        info = DeviceInfo(device_instance=config['device_instance'], device_address=allowed_address,
                          vendor_identifier=config.get('vendor_id', 0))
        cache.address_cache[allowed_address] = info
        cache.instance_cache[info.device_instance] = info
    application = ReadOnlyApplication.from_args(args, device_info_cache=cache)

    class Transport:
        async def ready(self):
            tasks = [task for layer in application.link_layers.values() for task in layer.server._transport_tasks]
            if tasks:
                await asyncio.shield(asyncio.gather(*tasks))
            await asyncio.gather(*(layer.server._local_transport_ready.wait() for layer in application.link_layers.values()))

        async def read_property(self, address, identifier, prop):
            result = await application.read_property(address, identifier, prop)
            if isinstance(result, ErrorRejectAbortNack):
                raise DriverError(str(result))
            if hasattr(result, 'get_value'):
                result = result.get_value()
            return result

        async def close(self):
            # BACpypes3 starts endpoint creation asynchronously, while its close()
            # only closes endpoints already assigned by a callback. Account for
            # cancellation before that callback to avoid leaking a UDP socket.
            tasks = [task for layer in application.link_layers.values() for task in layer.server._transport_tasks]
            for task in tasks:
                if not task.done():
                    for callback, _ in list(task._callbacks or ()):
                        if isinstance(callback, functools.partial) and callback.func.__module__.startswith('bacpypes3.'):
                            task.remove_done_callback(callback)
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            application.close()
            for task in tasks:
                if not task.cancelled() and task.exception() is None:
                    transport, _ = task.result()
                    transport.close()
            await asyncio.sleep(0)

    transport = Transport()
    transport.application = application
    return transport


class BACnetIPDriver(DeviceDriver):
    driver_id = 'bacnet_ip'

    def __init__(self, config, transport_factory=None):
        super().__init__(config)
        self.host = endpoint(config.get('host'), config['simulation'])
        if ':' in self.host:
            raise ConfigurationError('BACnet/IP v0.1 supports IPv4 only')
        self.port = integer(config.get('port', 47808), 'port', 1, 65535)
        self.target = f'{self.host}:{self.port}'
        self.transport_factory, self.transport = transport_factory, None
        if not config['simulation']:
            local = config.get('local_address')
            if not isinstance(local, str):
                raise ConfigurationError('BACnet local_address (numeric IP:port) is required')
            pieces = local.split(':')
            if len(pieces) not in (1, 2) or ':' in endpoint(pieces[0]):
                raise ConfigurationError('BACnet local_address must be numeric IPv4[:port]')
            if len(pieces) == 2:
                try:
                    local_port = int(pieces[1])
                except ValueError as exc:
                    raise ConfigurationError('invalid local_address port') from exc
                integer(local_port, 'local_address port', 0, 65535)
            integer(config.get('local_device_id', 4190000), 'local_device_id', 0, 4194303)
        if 'device_instance' in config:
            integer(config['device_instance'], 'device_instance', 0, 4194303)
        if 'vendor_id' in config:
            integer(config['vendor_id'], 'vendor_id', 0, 65535)
        self._lock = asyncio.Lock()

    async def connect(self):
        self.require_authorization()
        await self.disconnect()
        try:
            if self.transport_factory:
                self.transport = self.transport_factory(self.config, self.target)
            elif self.config['simulation']:
                from .simulation import SimulatedBACnet
                self.transport = SimulatedBACnet(self.config.get('objects'))
            else:
                self.transport = make_application(self.config, self.target)
            if inspect.isawaitable(self.transport):
                self.transport = await self.transport
            if hasattr(self.transport, 'ready'):
                await asyncio.wait_for(self.transport.ready(), self.timeout)
            self.connected, self.last_error = True, None
        except Exception as exc:
            self.last_error = str(exc)
            await self.disconnect()
            raise
        return await self.health_check()

    async def _property(self, identifier, prop):
        if not self.connected or not self.transport:
            raise DriverError('BACnet/IP is disconnected')
        return await asyncio.wait_for(self.transport.read_property(self.target, identifier, prop), self.timeout)

    async def read_points(self, points):
        async with self._lock:
            results = []
            for point in points:
                try:
                    mapping = point.get('mapping', {})
                    identifier = validate_bacnet_mapping(mapping)
                    raw = await self._property(identifier, 'presentValue')
                    if not isinstance(raw, (int, float)) or not math.isfinite(raw):
                        raise DriverError('BACnet presentValue is not a finite scalar')
                    value = raw * mapping.get('scale', 1) + mapping.get('offset', 0)
                    if not math.isfinite(value):
                        raise DriverError('BACnet scaled value is not finite')
                    metadata, complete = {}, True
                    if mapping.get('read_quality', True):
                        props = ['statusFlags', 'reliability']
                        if str(mapping['object_type']).startswith('analog'):
                            props.append('units')
                        for prop in props:
                            try:
                                metadata[prop] = await self._property(identifier, prop)
                            except Exception:
                                complete = False
                        quality = quality_from_metadata(metadata.get('statusFlags'), metadata.get('reliability'), complete)
                    else:
                        quality = 'uncertain'
                    device_unit = str(metadata['units']) if 'units' in metadata else None
                    if device_unit is not None:
                        normalized = UNITS.get(device_unit, device_unit)
                        if point.get('unit') and normalized != point['unit'] and quality == 'good':
                            quality = 'uncertain'
                    flags = list(metadata['statusFlags']) if 'statusFlags' in metadata else None
                    result = sample(point, value, raw, quality, device_unit=device_unit,
                        status_flags=flags, reliability=str(metadata.get('reliability')) if 'reliability' in metadata else None)
                    results.append(result)
                    self.last_error = None
                except Exception as error:
                    self.last_error = str(error)
                    results.append(sample(point, quality='bad', error=error))
            return results

    async def disconnect(self):
        if self.transport:
            result = self.transport.close()
            if inspect.isawaitable(result):
                await result
        self.transport = None
        self.connected = False
