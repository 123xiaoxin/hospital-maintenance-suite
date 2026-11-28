"""Read-only, in-process laboratory site. No hardware or network transport."""
import hashlib
import math
import time
from datetime import datetime

from .base import ConfigurationError, DeviceDriver, DriverError, sample
from ..honeywell.simulation import DEFAULT_SITE, POINT_DEFINITIONS, SiteRuntime, site_identity


class SimulatedSiteDriver(DeviceDriver):
    driver_id = 'simulation_site'
    version = '0.1.0'

    def __init__(self, config):
        super().__init__(config)
        if self.config['simulation'] is not True:
            raise ConfigurationError('simulation_site 仅支持 simulation=true，不是 Honeywell 真实通信驱动')
        try:
            self.site_id = site_identity(config.get('site_id', DEFAULT_SITE))
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from exc
        self.equipment_id = config.get('equipment_id')
        self.scenario = config.get('scenario', 'honeywell')
        if self.scenario not in ('honeywell', 'siemens', 'imported_tags'):
            raise ConfigurationError('未知模拟场景')
        if self.scenario == 'honeywell' and self.equipment_id not in {f'or-{index:02d}' for index in range(1, 6)}:
            raise ConfigurationError('模拟设备必须为 or-01..or-05')
        if not isinstance(self.equipment_id, str) or not self.equipment_id or len(self.equipment_id) > 500:
            raise ConfigurationError('模拟设备稳定 ID 无效')
        if not isinstance(config.get('db_path'), str) or not config['db_path']:
            raise ConfigurationError('simulation_site 需要 ECM runtime db_path')
        self.runtime = SiteRuntime(config['db_path'])

    def _tag_samples(self, points):
        result = []
        for point in points:
            mapping = point.get('mapping', {})
            kind = str(mapping.get('raw_type', 'unknown')).lower()
            address = mapping.get('native_address', mapping.get('user_address', ''))
            behavior = mapping.get('simulation_behavior', 'good')
            if behavior == 'timeout':
                raise TimeoutError('明确配置的隔离模拟超时')
            if behavior == 'bad':
                result.append(sample(point, quality='bad', error='明确配置的隔离模拟坏质量', simulated=True))
                continue
            if kind in ('boolean', 'bool'):
                raw = False
            elif kind in ('byte', 'char', 'short', 'word', 'int', 'integer', 'int16', 'uint16', 'long', 'dword',
                          'int32', 'uint32', 'int64', 'uint64', 'unsigned16', 'unsigned32', 'signed16', 'signed32'):
                raw = 0
            elif kind in ('float', 'float32', 'double', 'float64', 'real'):
                raw = 0.0 if str(address).endswith('104') else round(18.6 + math.sin(time.time() / 20), 3)
            else:
                result.append(sample(point, quality='bad', error='未知原始类型，不猜测解码', simulated=True, raw_type=kind))
                continue
            result.append(sample(point, value=raw, raw_value=raw, quality='good', simulated=True,
                                 source_timestamp=None, raw_type=mapping.get('raw_type', 'unknown'),
                                 simulation_site_id=self.site_id))
        return result

    def _running(self):
        state = self.runtime.status(self.site_id)
        if not state['running']:
            raise DriverError('模拟现场已停止；保留最近采样并按时间标记过期')
        return state

    async def connect(self):
        self._running()
        self.connected = True
        self.last_error = None

    async def read_points(self, points):
        if not self.connected:
            raise DriverError('模拟现场驱动未连接')
        state = self._running()
        if self.scenario != 'honeywell':
            return self._tag_samples(points)
        phase = time.time() - datetime.fromisoformat(state['started_at'].replace('Z', '+00:00')).timestamp()
        seed = int.from_bytes(hashlib.sha256(f'{self.site_id}:{self.equipment_id}'.encode()).digest()[:4], 'big')
        wave = math.sin(phase / 18 + (seed % 100) / 20)
        values = {'temperature': round(22 + 2.4 * wave, 2),
                  'humidity': round(52.5 + 7.2 * math.sin(phase / 23 + seed % 13), 2),
                  'fan': 1, 'chilled_valve': round(50 + 30 * wave, 1),
                  'airflow_valve': round(65 + 14 * math.sin(phase / 25 + seed % 7), 1),
                  'electric_heat': int(math.sin(phase / 45 + seed % 5) > 0.7),
                  'alarm': int(int(phase // 30) % 11 == 7 and self.equipment_id == 'or-05')}
        units = {key: unit for key, _, _, unit, _ in POINT_DEFINITIONS}
        results = []
        for point in points:
            mapping = point.get('mapping', {})
            if not isinstance(mapping, dict):
                results.append(sample(point, quality='bad', error='模拟点表 mapping 必须为对象', simulated=True))
                continue
            key = mapping.get('simulation_key')
            if key not in values or point.get('unit') != units.get(key):
                results.append(sample(point, quality='bad', error='模拟点表键或单位不匹配', simulated=True))
                continue
            if mapping.get('equipment_id', self.equipment_id) != self.equipment_id or mapping.get('site_id', self.site_id) != self.site_id:
                results.append(sample(point, quality='bad', error='模拟点表不属于此现场设备', simulated=True))
                continue
            results.append(sample(point, value=values[key], raw_value=values[key], quality='good',
                                  simulated=True, source_type='simulation', simulation_site_id=self.site_id))
        return results

    async def health_check(self):
        result = await super().health_check()
        result.update(site_id=self.site_id, equipment_id=self.equipment_id,
                      runtime_running=self.runtime.status(self.site_id)['running'], hardware_verified=False)
        return result

    async def disconnect(self):
        self.connected = False
