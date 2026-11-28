"""A provider registry whose result contract is independent of protocol drivers."""
import copy
import json

from .interfaces import local_interfaces
from ..drivers.base import utc_now
from ..honeywell.import_adapter import SymmetrEImportAdapter, _finite_json
from ..honeywell.simulation import discover_site


class Engine:
    def __init__(self, interface_reader=None):
        self.interface_reader = interface_reader or local_interfaces
        self._providers = {}
        self.register('local_interfaces', self._interfaces, '本机网卡与串口', description='只读取 Windows 本机配置；不开串口、不扫描网络')
        self.register('simulation_honeywell', discover_site, 'Honeywell 模拟现场', description='BNA 双通道、3 台 XL50、5 台手术室空调和 35 个测点')
        from ..multivendor.simulation import discover_siemens
        self.register('simulation_siemens', discover_siemens, 'Siemens / Kepware / WinCC 模拟现场',
                      description='由文档字段模拟 CSV 解析构建双通道、双控制器、逻辑分组和未验证 Tag')
        self.register('offline_import', SymmetrEImportAdapter().parse, '离线工程 CSV / JSON', description='ECM 中间导入格式，不读取原硬盘或专有数据库')
        self.register('known_gateway', self._gateway, '已知网关资料登记', description='根据用户提供的网关身份和通道登记；不连接地址')
        self.register('modbus_known', lambda config: self._known_protocol(config, 'modbus_tcp'),
                      'Modbus 已知设备与点表', description='解析明确的设备身份、已知地址及点表；不枚举站号')
        self.register('bacnet_known', lambda config: self._known_protocol(config, 'bacnet_ip'),
                      'BACnet 已知对象点表', description='解析明确的已知对象资料；不发送 Who-Is 或广播')
        self.register('honeywell_c_bus', None, 'Honeywell C-Bus 真实在线读取', available=False,
                      reason='尚未获得已验证的授权驱动、正式通信资料及现场验证；BNA-2CS 不作为 Modbus/BACnet 网关')

    def register(self, provider_id, provider, name=None, **metadata):
        if not isinstance(provider_id, str) or not provider_id or provider_id in self._providers:
            raise ValueError('Provider ID 无效或重复')
        if provider is not None and not callable(provider):
            raise ValueError('Provider 必须是 callable')
        self._providers[provider_id] = {'provider': provider, 'provider_id': provider_id,
                                        'name': name or provider_id, 'available': provider is not None,
                                        'read_only': True, 'active_discovery': False,
                                        'production_discovery_enabled': False, **metadata}

    def providers(self):
        return [{key: value for key, value in provider.items() if key != 'provider'}
                for provider in self._providers.values()]

    def local_interfaces(self):
        return self.interface_reader()

    def run(self, provider_id, config=None):
        if provider_id not in self._providers:
            raise ValueError(f'未知发现提供器：{provider_id}')
        entry = self._providers[provider_id]
        if not entry['available']:
            raise ValueError(entry.get('reason', f'{provider_id} 尚不可用'))
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise ValueError('发现配置必须为对象')
        _finite_json(config)
        for key in ('scan', 'scan_network', 'broadcast', 'probe', 'active_discovery'):
            if config.get(key):
                raise ValueError('本版发现仅解析已知资料和模拟源；未经授权的扫描及主动探测不可用')
        result = entry['provider'](copy.deepcopy(config))
        required = ('source_key', 'provider_id', 'mode', 'discovered_at', 'records', 'relationships', 'points', 'samples', 'raw_evidence')
        if not isinstance(result, dict) or any(key not in result for key in required):
            raise ValueError('发现提供器未输出统一 DTO')
        _finite_json(result)
        return result

    def _interfaces(self, config):
        result = self.local_interfaces()
        records = []
        for interface in [*result['network'], *result['serial']]:
            records.append({'external_id': interface['id'], 'kind': 'interface', 'name': interface['name'],
                            'address': interface.get('ip', interface.get('port', '')),
                            'protocol': 'local_configuration', 'identification_status': 'identified',
                            'evidence': [{'kind': 'local_interface_configuration', 'reference': interface['id']}],
                            'metadata': interface})
        return {'source_key': 'windows:local-interfaces', 'provider_id': 'local_interfaces', 'mode': 'known_protocol',
                'discovered_at': utc_now(), 'records': records, 'relationships': [], 'points': [], 'samples': [],
                'raw_evidence': {**result, 'configuration_only': True}}

    @staticmethod
    def _gateway(config):
        gateway_id = config.get('gateway_id', config.get('external_id'))
        address = config.get('address', '')
        if not isinstance(gateway_id, str) or not gateway_id.strip() or len(gateway_id) > 180:
            raise ValueError('必须提供明确且稳定的 gateway_id')
        if not isinstance(address, str) or not address or len(address) > 1000:
            raise ValueError('已知网关地址或接口字段不能为空')
        source_key = config.get('source_key', f'known-gateway:{gateway_id}')
        proof = [{'kind': 'manual_known_gateway', 'reference': source_key,
                  'note': '用户登记信息，未对现场网关发送请求'}]
        protocol = config.get('protocol', 'unknown')
        if protocol == 'excel5000_c_bus' and config.get('driver_id') in ('modbus_tcp', 'modbus_rtu', 'bacnet_ip'):
            raise ValueError('BNA / C-Bus 不得被当作 Modbus 或 BACnet 驱动')
        record = {'external_id': gateway_id, 'kind': 'gateway', 'name': config.get('name', gateway_id),
                  'manufacturer': config.get('manufacturer', ''), 'model': config.get('model', ''),
                  'address': address, 'protocol': protocol, 'identification_status': 'unknown',
                  'evidence': proof, 'metadata': {'configured': True, 'communication_verified': False}}
        records, relationships = [record], []
        if config.get('interface_id'):
            # Preserve the claimed interface as metadata only: a local interface
            # must be separately read before an actual identity relationship exists.
            record['metadata']['claimed_interface_id'] = config['interface_id']
        channels = config.get('channels', [])
        if not isinstance(channels, list) or len(channels) > 100:
            raise ValueError('通道必须为数组且最多 100 项')
        seen = {gateway_id}
        for channel in channels:
            if not isinstance(channel, dict):
                raise ValueError('通道必须为对象')
            channel_id = channel.get('channel_id', channel.get('external_id'))
            if not isinstance(channel_id, str) or not channel_id.strip() or channel_id in seen:
                raise ValueError('通道必须提供唯一 channel_id')
            seen.add(channel_id)
            records.append({'external_id': channel_id, 'kind': 'channel',
                            'name': channel.get('name', channel_id), 'protocol': channel.get('protocol', protocol),
                            'identification_status': 'unknown', 'evidence': proof,
                            'metadata': {'configured': True, 'communication_verified': False}})
            relationships.append({'source_external_id': gateway_id, 'target_external_id': channel_id,
                                  'relation_type': 'contains', 'confirmation_status': 'unconfirmed', 'evidence': proof})
        SymmetrEImportAdapter._validate({'schema_version': 1, 'source_key': source_key,
                                         'records': records, 'relationships': relationships})
        return {'source_key': source_key, 'provider_id': 'known_gateway', 'mode': 'known_protocol',
                'discovered_at': utc_now(), 'records': records, 'relationships': relationships, 'points': [],
                'samples': [], 'raw_evidence': {'configured_input': config, 'network_scanned': False,
                                               'industrial_traffic_sent': False, 'identity_verified': False}}

    @staticmethod
    def _known_protocol(config, default_driver):
        driver_id = config.get('driver_id', default_driver)
        if driver_id not in (('modbus_tcp', 'modbus_rtu') if default_driver == 'modbus_tcp' else ('bacnet_ip',)):
            raise ValueError('已知资料的 driver_id 与所选协议不一致')
        driver_config = copy.deepcopy(config.get('driver_config', {}))
        if not isinstance(driver_config, dict):
            raise ValueError('driver_config 必须为对象')
        driver_config.setdefault('simulation', False)
        driver_config['authorized'] = False
        # Instantiate only for static validation; no connect, socket or serial.
        if driver_id == 'modbus_tcp':
            from ..drivers.modbus_tcp import ModbusTCPDriver
            ModbusTCPDriver(driver_config)
        elif driver_id == 'modbus_rtu':
            from ..drivers.modbus_rtu import ModbusRTUDriver
            ModbusRTUDriver(driver_config)
        else:
            from ..drivers.bacnet_ip import BACnetIPDriver
            BACnetIPDriver(driver_config)
        document = {'schema_version': 1, 'source_key': config.get('source_key', ''),
                    'source_system': 'manual_known_protocol_metadata', 'records': config.get('records', []),
                    'relationships': config.get('relationships', []), 'points': config.get('points', []), 'samples': []}
        result = SymmetrEImportAdapter().parse({'format': 'json', 'content': json.dumps(document, ensure_ascii=False, allow_nan=False)})
        for record in result['records']:
            identity_text = f'{record.get("manufacturer", "")} {record.get("model", "")} {record.get("protocol", "")}'.lower()
            if any(token in identity_text for token in ('bna-2cs', 'q7055', 'xl50', 'excel 5000', 'excel5000_c_bus')):
                raise ValueError('Honeywell BNA/XL50 的 C-Bus 通信未经验证，不可改称通用协议')
            if record['kind'] == 'equipment':
                record['metadata'].update(driver_id=driver_id, config=driver_config,
                                          communication_verified=False, offline=False)
        for point in result['points']:
            if driver_id in ('modbus_tcp', 'modbus_rtu'):
                from ..drivers.decoding import validate_mapping
                validate_mapping(point['mapping'])
            else:
                from ..drivers.bacnet_ip import validate_bacnet_mapping
                validate_bacnet_mapping(point['mapping'])
        result.update(provider_id='modbus_known' if default_driver == 'modbus_tcp' else 'bacnet_known', mode='known_protocol')
        result['raw_evidence'].update(network_scanned=False, industrial_traffic_sent=False,
                                       live_sampling=False, configuration_only=True)
        return result
