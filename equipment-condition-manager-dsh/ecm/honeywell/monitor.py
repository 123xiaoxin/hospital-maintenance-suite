"""Five business-category fixtures. No C-Bus implementation, sockets or device commands."""
import asyncio
from copy import deepcopy
import math

from ..drivers.base import DeviceDriver, ConfigurationError, DriverError
from ..storage import utc_now

POINTS = (
    ('room_temperature', '室内温度（业务候选）', 'Float32', 'float32'),
    ('room_humidity', '室内湿度（业务候选）', 'Float32', 'float32'),
    ('water_valve', '冷水阀状态或反馈（待核实）', 'Int16', 'int16'),
    ('air_damper', '风阀状态或反馈（待核实）', 'Int16', 'int16'),
    ('unit_running', '机组运行状态（业务候选）', 'Boolean', 'boolean'),
)
CONFIG = {'simulation': True, 'honeywell_lab_runtime': True, 'laboratory_owned': True,
          'read_only': True, 'production_enabled': False, 'fixture_version': 1}
SCENARIOS = ('normal', 'zero', 'disconnect', 'timeout', 'point_failure', 'uncertain', 'freeze')


class HoneywellSimulationDriver(DeviceDriver):
    driver_id = 'honeywell_sim'
    version = '0.4.0'

    def __init__(self, config):
        if config != CONFIG:
            raise ConfigurationError('Only the fixed in-process SIMULATED fixture; no network targets accepted')
        super().__init__(config)
        self.scenario = 'normal'
        self.tick = 0
        self._last = None

    async def connect(self):
        self.connected = True

    async def read_points(self, points):
        if not self.connected:
            raise DriverError('SIMULATED_SESSION_DISCONNECTED')
        keys = [p.get('mapping', {}).get('fixture_key') for p in points]
        if not keys or len(keys) > 5 or len(set(keys)) != len(keys) or any(k not in {p[0] for p in POINTS} for k in keys):
            raise ConfigurationError('Only five declared simulation categories are readable')
        if self.scenario == 'disconnect':
            raise DriverError('SIMULATED_COMMUNICATION_INTERRUPTED')
        if self.scenario == 'timeout':
            async with asyncio.timeout(.05):
                await asyncio.sleep(.2)
        if self.scenario == 'freeze' and self._last:
            return [deepcopy(self._last[k]) | {'point_id': p['id']} for k, p in zip(keys, points)]
        self.tick += 1
        values = [round(22 + math.sin(self.tick/5), 3), round(47 + 3*math.cos(self.tick/7), 3),
                  self.tick % 101, (self.tick*3) % 101, self.tick % 4 != 0]
        if self.scenario == 'zero':
            values = [0.0, 0.0, 0, 0, False]
        timestamp = utc_now()
        rows = {}
        for (key, _, raw_type, _), value in zip(POINTS, values):
            failed = self.scenario == 'point_failure' and key == 'water_valve'
            rows[key] = {'raw_value': None if failed else value, 'raw_type': raw_type,
                         'quality': 'bad' if failed else ('uncertain' if self.scenario == 'uncertain' else 'good'),
                         'source_status_code': None, 'source_timestamp': timestamp, 'server_timestamp': None,
                         'error': 'SIMULATED_POINT_FAILURE' if failed else '', 'sample_origin': 'SIMULATED'}
        self._last = deepcopy(rows)
        return [rows[k] | {'point_id': p['id']} for k, p in zip(keys, points)]

    async def disconnect(self):
        self.connected = False


class HoneywellNativeAdapter:
    """Deliberate non-connecting placeholder until a licensed documented path is proven."""
    async def connect(self):
        raise ConfigurationError('BLOCKED: authorized source files, exact interface, point whitelist and validated read-only driver required')

    def capabilities(self):
        from ..acquisition import capabilities
        return capabilities('honeywell_c_bus')
