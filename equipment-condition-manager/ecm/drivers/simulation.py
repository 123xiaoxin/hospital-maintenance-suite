"""Deterministic laboratory devices. These are never field verification."""
import asyncio
import struct
from .base import DriverError, endpoint

DEFAULT_REGISTERS = {0: 186, 1: 234, 2: 500, 3: 0x4148, 4: 0}
DEFAULT_COILS = {0: True, 1: False, 2: True}


def simulated_response(pdu, registers=None, coils=None):
    registers = DEFAULT_REGISTERS if registers is None else {int(k): v for k, v in registers.items()}
    coils = DEFAULT_COILS if coils is None else {int(k): v for k, v in coils.items()}
    if len(pdu) != 5:
        return bytes([pdu[0] | 0x80 if pdu else 0x80, 3])
    fc, address, count = struct.unpack('>BHH', pdu)
    if fc not in (1, 2, 3, 4):
        return bytes([fc | 0x80, 1])
    if not 1 <= count <= (2000 if fc in (1, 2) else 125) or address + count > 65536:
        return bytes([fc | 0x80, 3])
    memory = coils if fc in (1, 2) else registers
    if any(address + index not in memory for index in range(count)):
        return bytes([fc | 0x80, 2])
    if fc in (1, 2):
        data = bytearray((count + 7) // 8)
        for index in range(count):
            if memory[address + index]:
                data[index // 8] |= 1 << (index % 8)
        data = bytes(data)
    else:
        data = struct.pack('>' + 'H' * count, *(memory[address + index] for index in range(count)))
    return bytes([fc, len(data)]) + data


class ModbusSimulator:
    """Real loopback TCP server, including optional framing faults for tests."""
    def __init__(self, host='127.0.0.1', port=0, registers=None, coils=None, unit_id=1,
                 fault=None, fragment=False):
        self.host = endpoint(host, True)
        self.port, self.registers, self.coils, self.unit_id = port, registers, coils, unit_id
        self.fault, self.fragment = fault, fragment
        self.server = None
        self.requests, self.clients = [], set()

    async def start(self):
        self.server = await asyncio.start_server(self._client, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _client(self, reader, writer):
        self.clients.add(writer)
        try:
            while True:
                header = await reader.readexactly(7)
                tid, protocol, length, unit = struct.unpack('>HHHB', header)
                if protocol != 0 or not 2 <= length <= 254:
                    return
                pdu = await reader.readexactly(length - 1)
                self.requests.append((unit, pdu))
                if self.fault == 'disconnect':
                    return
                if self.fault == 'timeout':
                    await reader.read()
                    return
                if unit != self.unit_id:
                    reply = bytes([pdu[0] | 0x80, 11])
                else:
                    reply = simulated_response(pdu, self.registers, self.coils)
                if self.fault == 'byte_count':
                    reply = bytes([reply[0], reply[1] + 1]) + reply[2:]
                reply_tid = tid + 1 if self.fault == 'transaction' else tid
                packet = struct.pack('>HHHB', reply_tid & 0xFFFF, 0, len(reply) + 1, unit) + reply
                if self.fragment:
                    for byte in packet:
                        writer.write(bytes([byte]))
                        await writer.drain()
                        await asyncio.sleep(0)
                else:
                    writer.write(packet)
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        clients = list(self.clients)
        for writer in clients:
            writer.close()
        if clients:
            await asyncio.gather(*(writer.wait_closed() for writer in clients), return_exceptions=True)

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *_):
        await self.close()


class SimulatedSerial:
    """Injected byte-level serial interface; CRC is checked both directions."""
    def __init__(self, registers=None, coils=None, unit_id=1, fault=None, **settings):
        self.registers, self.coils, self.unit_id = registers, coils, unit_id
        self.fault, self.settings = fault, settings
        self.timeout, self.is_open = settings.get('timeout', 1), True
        self.requests, self.buffer = [], b''

    def reset_input_buffer(self):
        self.buffer = b''

    def write(self, request):
        from .modbus_rtu import crc16, frame
        if not self.is_open:
            raise DriverError('serial is closed')
        if len(request) != 8 or crc16(request[:-2]) != struct.unpack('<H', request[-2:])[0]:
            raise DriverError('invalid simulated RTU request CRC')
        self.requests.append(request)
        if self.fault == 'timeout' or request[0] != self.unit_id:
            return len(request)
        response = bytes([self.unit_id]) + simulated_response(request[1:-2], self.registers, self.coils)
        if self.fault == 'station':
            response = bytes([self.unit_id + 1]) + response[1:]
        self.buffer = frame(response)
        if self.fault == 'crc':
            self.buffer = self.buffer[:-1] + bytes([self.buffer[-1] ^ 1])
        if self.fault == 'truncate':
            self.buffer = self.buffer[:-3]
        return len(request)

    def read(self, size):
        # Fragment reads deliberately, to exercise real exact-read handling.
        result, self.buffer = self.buffer[:min(size, 2)], self.buffer[min(size, 2):]
        return result

    def close(self):
        self.is_open = False


class SimulatedBACnet:
    def __init__(self, objects=None):
        self.objects = objects if objects is not None else {
            'analog-input,1': {'presentValue': 18.6, 'units': 'degrees-celsius',
                             'statusFlags': [False, False, False, False], 'reliability': 'no-fault-detected'},
            'binary-input,1': {'presentValue': 1, 'statusFlags': [False] * 4, 'reliability': 0},
            'multi-state-value,1': {'presentValue': 2, 'statusFlags': [False] * 4, 'reliability': 0}}
        self.requests, self.closed = [], False

    async def read_property(self, address, identifier, prop):
        self.requests.append((address, identifier, prop))
        if self.closed:
            raise DriverError('BACnet simulator closed')
        try:
            return self.objects[identifier][prop]
        except KeyError as exc:
            raise DriverError(f'unknown BACnet object/property: {identifier}.{prop}') from exc

    def close(self):
        self.closed = True
