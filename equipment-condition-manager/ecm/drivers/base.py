"""The deliberately read-only driver SPI and shared validation."""
import ipaddress
import math
from datetime import datetime, timezone


class DriverError(RuntimeError):
    pass


class ConfigurationError(ValueError):
    pass


class DependencyError(DriverError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def integer(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ConfigurationError(f'{name} must be an integer in {minimum}..{maximum}')
    return value


def number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigurationError(f'{name} must be finite')
    return value


def endpoint(host, simulation=False):
    """Only a known numeric unicast address; no DNS, discovery or broadcast."""
    try:
        address = ipaddress.ip_address(host)
    except (ValueError, TypeError) as exc:
        raise ConfigurationError('host must be a known numeric IP address') from exc
    if address.is_multicast or address.is_unspecified or str(address) == '255.255.255.255':
        raise ConfigurationError('broadcast/multicast/unspecified addresses are forbidden')
    if address.version == 4 and str(address).endswith('.255'):
        raise ConfigurationError('potential directed-broadcast address is forbidden')
    if simulation and not address.is_loopback:
        raise ConfigurationError('simulation network traffic must remain on loopback')
    return str(address)


def sample(point, value=None, raw_value=None, quality='good', error=None, **metadata):
    if isinstance(value, bool):
        value = int(value)
    result = {'point_id': point['id'], 'value': value, 'raw_value': raw_value,
              'quality': quality, 'unit': point.get('unit', ''), 'observed_at': utc_now(),
              'mapping_version': point.get('mapping_version', 1)}
    if error:
        result['error'] = str(error)
    result.update(metadata)
    return result


class DeviceDriver:
    driver_id = 'base'
    version = '0.1.0'

    def __init__(self, config):
        if not isinstance(config, dict):
            raise ConfigurationError('driver config must be an object')
        self.config = dict(config)
        if type(self.config.get('simulation')) is not bool:
            raise ConfigurationError('simulation must explicitly be true or false')
        if 'authorized' in self.config and type(self.config['authorized']) is not bool:
            raise ConfigurationError('authorized must be a boolean')
        self.timeout = number(self.config.get('timeout', 3), 'timeout')
        if not 0.05 <= self.timeout <= 30:
            raise ConfigurationError('timeout must be between 0.05 and 30 seconds')
        self.connected = False
        self.last_error = None

    def require_authorization(self):
        if not self.config['simulation'] and self.config.get('authorized') is not True:
            raise ConfigurationError('production connection requires explicit authorized=true')

    async def connect(self):
        raise NotImplementedError

    async def read_points(self, points):
        raise NotImplementedError

    async def health_check(self):
        return {'driver_id': self.driver_id, 'connected': self.connected,
                'last_error': self.last_error, 'driver_version': self.version,
                'simulation': self.config['simulation']}

    async def disconnect(self):
        raise NotImplementedError
