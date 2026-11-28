"""Small TCP Modbus client exposing exactly four read function codes."""
import asyncio
import struct
from .base import DeviceDriver, DriverError, endpoint, integer, sample
from .decoding import decode, parse_read_response, read_groups, read_request


class ModbusTCPDriver(DeviceDriver):
    driver_id = 'modbus_tcp'

    def __init__(self, config):
        super().__init__(config)
        self.host = endpoint(config.get('host'), config['simulation'])
        self.port = integer(config.get('port', 502), 'port', 1, 65535)
        self.unit_id = integer(config.get('unit_id', 1), 'unit_id', 1, 247)
        self.reader = self.writer = None
        self.transaction_id = 0
        self._lock = asyncio.Lock()

    async def connect(self):
        self.require_authorization()
        await self.disconnect()
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), self.timeout)
            self.connected, self.last_error = True, None
        except Exception as exc:
            self.last_error = str(exc)
            raise DriverError(f'Modbus TCP connection failed: {exc}') from exc
        return await self.health_check()

    async def _read(self, fc, address, count, unit):
        if not self.connected or self.writer is None:
            raise DriverError('Modbus TCP is disconnected')
        self.transaction_id = (self.transaction_id + 1) & 0xFFFF
        tid = self.transaction_id
        pdu = read_request(fc, address, count)
        packet = struct.pack('>HHHB', tid, 0, len(pdu) + 1, unit) + pdu
        try:
            async with asyncio.timeout(self.timeout):
                self.writer.write(packet)
                await self.writer.drain()
                header = await self.reader.readexactly(7)
                reply_tid, protocol, length, reply_unit = struct.unpack('>HHHB', header)
                if reply_tid != tid or protocol != 0 or reply_unit != unit or not 2 <= length <= 254:
                    raise DriverError('invalid Modbus TCP MBAP header')
                response = await self.reader.readexactly(length - 1)
        except Exception as exc:
            self.last_error = str(exc) or type(exc).__name__
            await self.disconnect()
            raise DriverError(self.last_error) from exc
        return parse_read_response(response, fc, count)

    async def read_points(self, points):
        async with self._lock:
            results = [None] * len(points)
            groups, errors = read_groups(points, self.unit_id)
            for index, point, error in errors:
                results[index] = sample(point, quality='bad', error=error)
            for group in groups:
                try:
                    values = await self._read(group['fc'], group['address'], group['count'], group['unit'])
                    self.last_error = None
                    for index, point, address, count in group['points']:
                        try:
                            start = address - group['address']
                            raw, value = decode(values[start:start + count], point.get('mapping', {}))
                            results[index] = sample(point, value, raw)
                        except (ValueError, DriverError) as error:
                            results[index] = sample(point, quality='bad', error=error)
                except Exception as error:
                    self.last_error = str(error)
                    for index, point, _, _ in group['points']:
                        results[index] = sample(point, quality='bad', error=error)
            return results

    async def health_check(self):
        if self.writer and (self.writer.is_closing() or self.reader.at_eof()):
            self.connected = False
        return await super().health_check()

    async def disconnect(self):
        if self.writer:
            self.writer.close()
            try:
                await asyncio.wait_for(self.writer.wait_closed(), self.timeout)
            except (OSError, asyncio.TimeoutError):
                pass
        self.reader = self.writer = None
        self.connected = False
