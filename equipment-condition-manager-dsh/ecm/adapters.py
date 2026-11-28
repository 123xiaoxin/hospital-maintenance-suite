"""Small capability catalog; adapters never imply a verified production link."""
from copy import deepcopy
from .drivers.base import ConfigurationError


class AdapterRegistry:
    def __init__(self):
        self._adapters = {}
        entries = [
            ('csv', 'CSV 测量导入', False, True, False, 'offline'),
            ('kepware_csv', 'Kepware Tag CSV', False, True, False, 'documented_sample'),
            ('wincc_csv', 'WinCC 中间映射', False, True, False, 'intermediate_only'),
            ('symmetre_intermediate', 'Honeywell 中间映射', False, True, False, 'intermediate_only'),
            ('simulation_site', 'Honeywell / Siemens 模拟', True, False, True, 'simulation'),
            ('modbus_tcp', 'Modbus TCP 只读', False, False, True, 'loopback_tested'),
            ('modbus_rtu', 'Modbus RTU 只读', False, False, True, 'memory_frame_tested'),
            ('bacnet_ip', 'BACnet/IP 已知对象只读', False, False, True, 'local_tested'),
            ('opc_ua', 'OPC UA 本机加密实验', True, False, True, 'local_lab_only'),
            ('opc_da', 'OPC DA 独立 Mock 桥', False, False, True, 'mock_only'),
        ]
        for identifier, name, discovery, imports, read, scope in entries:
            self.register(identifier, name, supports_discovery=discovery,
                          supports_import=imports, supports_read=read,
                          supports_subscribe=False, verification_scope=scope)

    def register(self, adapter_id, name, **capabilities):
        if not isinstance(adapter_id, str) or not adapter_id or adapter_id in self._adapters:
            raise ConfigurationError('adapter_id must be unique and nonempty')
        entry = {'adapter_id': adapter_id, 'name': name, 'read_only': True,
                 'production_enabled': False, 'supports_discovery': False,
                 'supports_import': False, 'supports_read': False, 'supports_subscribe': False,
                 'available': True, 'real_connection_status': 'BLOCKED',
                 'production_disabled_reason': '仅验证模拟、离线或本机隔离实验；医院生产连接未获授权'}
        for field in ('supports_discovery', 'supports_import', 'supports_read', 'supports_subscribe'):
            if field in capabilities and type(capabilities[field]) is not bool:
                raise ConfigurationError(f'{field} must be a boolean')
        entry.update(capabilities)
        if entry.get('read_only') is not True or entry.get('production_enabled') is not False:
            raise ConfigurationError('this release only catalogs read-only disabled production adapters')
        self._adapters[adapter_id] = entry

    def list(self):
        entries = deepcopy(list(self._adapters.values()))
        for entry in entries:
            if entry['adapter_id'] == 'opc_ua':
                from importlib import metadata, util
                try:
                    entry['available'] = metadata.version('asyncua') == '2.0.1' and util.find_spec('asyncua') is not None
                except (metadata.PackageNotFoundError, ImportError, ValueError):
                    entry['available'] = False
                if not entry['available']:
                    entry['unavailable_reason'] = '需要安装项目 requirements-opc.txt（asyncua==2.0.1）'
        return entries

    def get(self, adapter_id):
        if adapter_id not in self._adapters:
            raise ConfigurationError(f'unknown adapter: {adapter_id}')
        return next(entry for entry in self.list() if entry['adapter_id'] == adapter_id)

    def create(self, adapter_id, config=None, driver_registry=None, store=None):
        return Adapter(self.get(adapter_id), config or {}, driver_registry, store)


class Adapter:
    """Thin common SPI over existing parsers, discovery and read-only drivers.

    A false capability is rejected explicitly. No discovery is inferred from
    register reads, and subscribing is not advertised by polling adapters.
    """
    def __init__(self, capabilities, config, driver_registry=None, store=None):
        if not isinstance(config, dict):
            raise ConfigurationError('adapter config must be an object')
        self.capabilities = deepcopy(capabilities)
        self.adapter_id = capabilities['adapter_id']
        self.config = deepcopy(config)
        self._driver = None
        self._registry = driver_registry
        self._store = store

    def _require(self, capability):
        if not self.capabilities.get(capability):
            raise ConfigurationError(f'{self.adapter_id} does not support {capability}')
        if not self.capabilities.get('available'):
            raise ConfigurationError(self.capabilities.get('unavailable_reason', 'adapter unavailable'))

    def import_file(self):
        self._require('supports_import')
        if self.adapter_id in ('kepware_csv', 'wincc_csv'):
            from .multivendor.importers import parse
            return parse(self.adapter_id, self.config)
        if self.adapter_id == 'symmetre_intermediate':
            from .honeywell.import_adapter import SymmetrEImportAdapter
            return SymmetrEImportAdapter().parse(self.config)
        if self.adapter_id == 'csv':
            if self._store is None:
                raise ConfigurationError('Measurement CSV preview requires the equipment Store')
            from .imports import Imports
            return Imports(self._store).preview(self.config)
        raise ConfigurationError('Unknown import contract')

    async def connect(self):
        self._require('supports_read')
        if self._driver is None:
            from .drivers.registry import Registry
            registry = self._registry or Registry()
            self._driver = registry.create(self.adapter_id, self.config)
        return await self._driver.connect()

    async def discover(self, root_node_id=None, max_depth=2, max_nodes=100):
        self._require('supports_discovery')
        if self.adapter_id == 'simulation_site':
            from .discovery.engine import Engine
            provider = 'simulation_siemens' if self.config.get('scenario') == 'siemens' else 'simulation_honeywell'
            return Engine().run(provider, self.config)
        if self._driver is None:
            raise ConfigurationError('connect before browsing the configured OPC UA laboratory')
        return await self._driver.browse(root_node_id, max_depth, max_nodes)

    async def read_points(self, points):
        self._require('supports_read')
        if self._driver is None:
            raise ConfigurationError('connect before reading confirmed points')
        return await self._driver.read_points(points)

    async def disconnect(self):
        if self._driver is not None:
            try:
                await self._driver.disconnect()
            finally:
                self._driver = None

    async def subscribe(self, *_args, **_kwargs):
        self._require('supports_subscribe')
