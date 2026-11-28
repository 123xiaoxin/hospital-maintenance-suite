"""Shared Modbus decoding. Address bases are explicit, never guessed."""
import math
import struct
from .base import ConfigurationError, DriverError, integer, number

TYPES = {'uint16': ('H', 1), 'int16': ('h', 1), 'uint32': ('I', 2),
         'int32': ('i', 2), 'float32': ('f', 2)}
READ_FUNCTIONS = (1, 2, 3, 4)


def validate_mapping(mapping, default_unit=1):
    if not isinstance(mapping, dict):
        raise ConfigurationError('mapping must be an object')
    fc = integer(mapping.get('function_code', 3), 'function_code', 1, 4)
    address = integer(mapping.get('address'), 'address', 0, 999999)
    base = integer(mapping.get('address_base', 0), 'address_base', 0, 999999)
    wire_address = address - base
    dtype = mapping.get('data_type', 'bool' if fc in (1, 2) else 'uint16')
    if fc in (1, 2):
        if dtype != 'bool':
            raise ConfigurationError('FC01/02 point data_type must be bool')
        count = 1
    else:
        if dtype not in TYPES:
            raise ConfigurationError('unsupported Modbus data_type')
        count = TYPES[dtype][1]
    declared_count = mapping.get('register_count', mapping.get('count', count))
    if type(declared_count) is not int or declared_count != count:
        raise ConfigurationError('register_count must match the scalar data_type width')
    integer(wire_address, 'wire_address', 0, 65535)
    if wire_address + count > 65536:
        raise ConfigurationError('read range exceeds address space')
    unit = integer(mapping.get('unit_id', default_unit), 'unit_id', 1, 247)
    if mapping.get('byte_order', 'big') not in ('big', 'little'):
        raise ConfigurationError('byte_order must be big or little')
    if mapping.get('word_order', 'big') not in ('big', 'little'):
        raise ConfigurationError('word_order must be big or little')
    number(mapping.get('scale', 1), 'scale')
    number(mapping.get('offset', 0), 'offset')
    return fc, wire_address, count, unit


def decode(values, mapping):
    fc = mapping.get('function_code', 3)
    if fc in (1, 2):
        raw = bool(values[0])
        return raw, raw
    dtype = mapping.get('data_type', 'uint16')
    fmt, count = TYPES[dtype]
    if len(values) != count:
        raise DriverError('register count mismatch')
    words = [struct.pack('>H', integer(v, 'register', 0, 65535)) for v in values]
    if mapping.get('word_order', 'big') == 'little':
        words.reverse()
    if mapping.get('byte_order', 'big') == 'little':
        words = [word[::-1] for word in words]
    raw = struct.unpack('>' + fmt, b''.join(words))[0]
    value = raw * mapping.get('scale', 1) + mapping.get('offset', 0)
    if not math.isfinite(value):
        raise DriverError('non-finite register value')
    return raw, value


def read_request(fc, address, count):
    if fc not in READ_FUNCTIONS:
        raise ConfigurationError('only FC01/02/03/04 are permitted')
    integer(address, 'address', 0, 65535)
    integer(count, 'count', 1, 2000 if fc < 3 else 125)
    if address + count > 65536:
        raise ConfigurationError('read range exceeds address space')
    return struct.pack('>BHH', fc, address, count)


def parse_read_response(pdu, fc, count):
    if len(pdu) < 2:
        raise DriverError('truncated Modbus response')
    if pdu[0] == (fc | 0x80):
        if len(pdu) != 2:
            raise DriverError('malformed Modbus exception')
        raise DriverError(f'Modbus exception {pdu[1]}')
    if pdu[0] != fc:
        raise DriverError('Modbus function mismatch')
    expected = (count + 7) // 8 if fc in (1, 2) else count * 2
    if pdu[1] != expected or len(pdu) != expected + 2:
        raise DriverError('Modbus byte-count mismatch')
    data = pdu[2:]
    if fc in (1, 2):
        return [bool(data[i // 8] & (1 << (i % 8))) for i in range(count)]
    return list(struct.unpack('>' + 'H' * count, data))


def read_groups(points, default_unit=1):
    """Merge only adjacent explicitly configured point ranges, never gaps."""
    valid, errors = [], []
    for index, point in enumerate(points):
        try:
            mapping = point.get('mapping', {})
            fc, address, count, unit = validate_mapping(mapping, default_unit)
            valid.append((unit, fc, address, count, index, point))
        except (ValueError, TypeError, KeyError) as exc:
            errors.append((index, point, exc))
    groups = []
    for unit, fc, address, count, index, point in sorted(valid, key=lambda item: item[:3]):
        limit = 2000 if fc in (1, 2) else 125
        if (groups and groups[-1]['unit'] == unit and groups[-1]['fc'] == fc
                and address <= groups[-1]['address'] + groups[-1]['count']
                and max(address + count, groups[-1]['address'] + groups[-1]['count'])
                - groups[-1]['address'] <= limit):
            group = groups[-1]
            group['count'] = max(group['count'], address + count - group['address'])
            group['points'].append((index, point, address, count))
        else:
            groups.append({'unit': unit, 'fc': fc, 'address': address, 'count': count,
                           'points': [(index, point, address, count)]})
    return groups, errors
