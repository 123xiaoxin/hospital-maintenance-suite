"""Modbus RTU CRC/framing with an optional pySerial transport."""
import asyncio
import struct
import time
from .base import DeviceDriver, ConfigurationError, DependencyError, DriverError, integer, sample
from .decoding import decode, parse_read_response, read_groups, read_request


def crc16(payload):
    value = 0xFFFF
    for byte in payload:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0xA001 if value & 1 else value >> 1
    return value


def frame(payload):
    return payload + struct.pack('<H', crc16(payload))


class ModbusRTUDriver(DeviceDriver):
    driver_id = 'modbus_rtu'

    def __init__(self, config, serial_factory=None):
        super().__init__(config)
        self.port = config.get('port', config.get('com_port'))
        if not isinstance(self.port, str) or not self.port.strip():
            raise ConfigurationError('RTU port is required')
        self.baudrate = integer(config.get('baudrate', 9600), 'baudrate', 300, 4000000)
        self.bytesize = integer(config.get('bytesize', config.get('data_bits', 8)), 'bytesize', 8, 8)
        self.parity = config.get('parity', 'E').upper()
        if self.parity not in ('N', 'E', 'O'):
            raise ConfigurationError('parity must be N, E or O')
        self.stopbits = config.get('stopbits', config.get('stop_bits', 1))
        if isinstance(self.stopbits, bool) or self.stopbits not in (1, 2):
            raise ConfigurationError('stopbits must be 1 or 2')
        self.unit_id = integer(config.get('unit_id', config.get('station_id', 1)), 'unit_id', 1, 247)
        self.serial_factory = serial_factory
        self.serial = None
        self._io_task = None
        self._lock = asyncio.Lock()
        self._last_exchange = 0
        bits = 1 + self.bytesize + (self.parity != 'N') + self.stopbits
        self._gap = 0.00175 if self.baudrate > 19200 else 3.5 * bits / self.baudrate

    async def connect(self):
        self.require_authorization()
        await self.disconnect()
        factory = self.serial_factory
        if factory is None:
            if self.config['simulation']:
                from .simulation import SimulatedSerial
                factory = lambda **settings: SimulatedSerial(self.config.get('registers'),
                    self.config.get('coils'), unit_id=self.unit_id, **settings)
            else:
                try:
                    import serial
                    factory = serial.Serial
                except ImportError as exc:
                    raise DependencyError('Modbus RTU requires pyserial==3.5') from exc
        try:
            self.serial = await asyncio.to_thread(factory, port=self.port, baudrate=self.baudrate,
                bytesize=self.bytesize, parity=self.parity, stopbits=self.stopbits,
                timeout=self.timeout, write_timeout=self.timeout)
            self.connected, self.last_error = True, None
        except Exception as exc:
            self.last_error = str(exc)
            raise DriverError(f'Modbus RTU connection failed: {exc}') from exc
        return await self.health_check()

    def _exchange(self, fc, address, count, unit):
        if not self.connected or self.serial is None:
            raise DriverError('Modbus RTU is disconnected')
        serial_port = self.serial
        # A bounded synchronous exchange cannot outlive its serial timeout.
        remaining_gap = self._gap - (time.monotonic() - self._last_exchange)
        if remaining_gap > 0:
            time.sleep(remaining_gap)
        request = frame(bytes([unit]) + read_request(fc, address, count))
        serial_port.reset_input_buffer()
        if serial_port.write(request) != len(request):
            raise DriverError('incomplete RTU request transmission')
        deadline = time.monotonic() + self.timeout

        def exact(size):
            output = bytearray()
            while len(output) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DriverError('RTU response timeout')
                serial_port.timeout = remaining
                chunk = serial_port.read(size - len(output))
                if not chunk:
                    raise DriverError('truncated or timed-out RTU response')
                output.extend(chunk)
            return bytes(output)

        try:
            header = exact(3)
            if header[0] != unit:
                raise DriverError('RTU station mismatch')
            if header[1] == (fc | 0x80):
                response = header + exact(2)
            else:
                if header[1] != fc or header[2] > 250:
                    raise DriverError('invalid RTU response header')
                response = header + exact(header[2] + 2)
            if crc16(response[:-2]) != struct.unpack('<H', response[-2:])[0]:
                raise DriverError('RTU CRC mismatch')
            return parse_read_response(response[1:-2], fc, count)
        finally:
            self._last_exchange = time.monotonic()

    async def read_points(self, points):
        async with self._lock:
            results = [None] * len(points)
            groups, errors = read_groups(points, self.unit_id)
            for index, point, error in errors:
                results[index] = sample(point, quality='bad', error=error)
            for group in groups:
                try:
                    self._io_task = asyncio.create_task(asyncio.to_thread(self._exchange, group['fc'],
                        group['address'], group['count'], group['unit']))
                    try:
                        values = await asyncio.shield(self._io_task)
                    except asyncio.CancelledError:
                        # A Python worker thread cannot be forcibly stopped. Wait
                        # for its finite serial deadline before releasing the bus.
                        try:
                            await asyncio.shield(self._io_task)
                        except Exception:
                            pass
                        raise
                    finally:
                        self._io_task = None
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

    async def disconnect(self):
        async with self._lock:
            serial_port = self.serial
            if serial_port:
                await asyncio.to_thread(serial_port.close)
            self.serial = None
            self.connected = False
