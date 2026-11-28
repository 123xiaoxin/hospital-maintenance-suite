"""Independent OPC DA mock bridge; actual Windows COM/DCOM is unavailable.

No COM object creation, registry search, DCOM changes or production service is
performed. This is a contract fixture, not an OPC DA wire implementation.
"""
import asyncio
import math
from datetime import datetime, timezone
from .base import ConfigurationError, DeviceDriver, DriverError, sample


class OPCDABridgeDriver(DeviceDriver):
    driver_id = 'opc_da'
    version = '0.2.0'

    def __init__(self, config):
        super().__init__(config)
        if config['simulation'] is not True or config.get('bridge_mode', 'mock') != 'mock':
            raise ConfigurationError('real OPC DA COM/DCOM is BLOCKED; only independent mock bridge is enabled')
        self.items = config.get('mock_items', {})
        if not isinstance(self.items, dict) or len(self.items) > 1000:
            raise ConfigurationError('mock_items must be an object of at most 1000 items')
        self.available = config.get('mock_available', True)
        if type(self.available) is not bool:
            raise ConfigurationError('mock_available must be a boolean')
        self.delay = config.get('mock_delay', 0)
        if type(self.delay) not in (int, float) or not math.isfinite(self.delay) or not 0 <= self.delay <= 30:
            raise ConfigurationError('mock_delay must be between 0 and 30 seconds')

    async def connect(self):
        if not self.available:
            self.last_error = 'OPC DA mock bridge unavailable'
            raise DriverError(self.last_error)
        self.connected, self.last_error = True, None
        return await self.health_check()

    async def read_points(self, points):
        if not isinstance(points, list) or len(points) > 1000:
            raise ConfigurationError('read requires at most 1000 explicit Item IDs')
        rows = []
        for point in points:
            try:
                if not self.connected or not self.available:
                    raise DriverError('OPC DA mock bridge disconnected')
                async with asyncio.timeout(self.timeout):
                    await asyncio.sleep(self.delay)
                    item_id = point.get('mapping', {}).get('item_id')
                    if not isinstance(item_id, str) or item_id not in self.items:
                        raise ConfigurationError('Item ID missing from explicit mock point list')
                    item = self.items[item_id]
                    if not isinstance(item, dict):
                        raise ConfigurationError('mock item must include value/type/quality/timestamp')
                    raw = item.get('raw_value')
                    quality_code = item.get('quality', 192)
                    if type(quality_code) is not int or not 0 <= quality_code <= 65535:
                        raise ConfigurationError('invalid OPC DA quality word')
                    quality = {0xC0: 'good', 0x40: 'uncertain'}.get(quality_code & 0xC0, 'bad')
                    raw_type = item.get('raw_type', 'unknown')
                    value = None
                    if quality != 'bad':
                        if raw_type in ('Boolean', 'Bool') and type(raw) is bool:
                            value = int(raw)
                        elif raw_type in ('Float', 'Double', 'Float32', 'Int16', 'Int32', 'UInt16', 'UInt32') and type(raw) in (int, float) and math.isfinite(raw):
                            value = raw
                        else:
                            raise ConfigurationError(f'unsupported raw type: {raw_type}')
                    timestamp = item.get('source_timestamp')
                    if timestamp is not None:
                        dt = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
                        if dt.tzinfo is None:
                            raise ConfigurationError('OPC DA mock source_timestamp requires timezone')
                        timestamp = dt.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
                    rows.append(sample(point, value, raw, quality, source_timestamp=timestamp,
                        source_type='opc_da_mock', raw_type=raw_type, source_status_code=quality_code,
                        native_tag=item_id, sample_origin='SIMULATED'))
            except Exception as exc:
                self.last_error = str(exc) or type(exc).__name__
                rows.append(sample(point, quality='bad', error=self.last_error,
                    source_timestamp=None, source_type='opc_da_mock', sample_origin='SIMULATED'))
        return rows

    async def health_check(self):
        result = await super().health_check()
        result.update(read_only=True, bridge_mode='mock', production_enabled=False,
                      com_dcom_status='BLOCKED', reason='authorized isolated Windows COM test environment required')
        return result

    async def disconnect(self):
        self.connected = False
