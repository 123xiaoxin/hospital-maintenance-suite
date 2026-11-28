"""Isolated registration, disabling and exact optional dependency reporting."""
import importlib.util
from importlib import metadata
from .base import ConfigurationError, DependencyError


class Registry:
    def __init__(self):
        from .modbus_tcp import ModbusTCPDriver
        from .modbus_rtu import ModbusRTUDriver
        from .bacnet_ip import BACnetIPDriver
        from .simulation_site import SimulatedSiteDriver
        from .opc_ua import OPCUADriver
        from .opc_da import OPCDABridgeDriver
        self._drivers = {}
        self.register('modbus_tcp', ModbusTCPDriver, '0.1.0')
        self.register('modbus_rtu', ModbusRTUDriver, '0.1.0', [('pyserial', 'serial', '3.5')])
        self.register('bacnet_ip', BACnetIPDriver, '0.1.0', [('bacpypes3', 'bacpypes3', '0.0.107')])
        self.register('simulation_site', SimulatedSiteDriver, '0.1.0')
        self.register('opc_ua', OPCUADriver, '0.2.0', [('asyncua', 'asyncua', '2.0.1')])
        self.register('opc_da', OPCDABridgeDriver, '0.2.0')

    def register(self, driver_id, factory, version='0.1.0', dependencies=()):
        if not isinstance(driver_id, str) or not driver_id or not callable(factory):
            raise ConfigurationError('driver_id and factory are required')
        if driver_id in self._drivers:
            raise ConfigurationError(f'driver already registered: {driver_id}')
        self._drivers[driver_id] = {'factory': factory, 'driver_version': version,
            'dependencies': list(dependencies), 'enabled': True, 'disabled_reason': None}

    def disable(self, driver_id, reason='disabled by operator'):
        entry = self._entry(driver_id)
        entry.update(enabled=False, disabled_reason=str(reason))

    def enable(self, driver_id):
        self._entry(driver_id).update(enabled=True, disabled_reason=None)

    def _entry(self, driver_id):
        try:
            return self._drivers[driver_id]
        except KeyError as exc:
            raise ConfigurationError(f'unknown driver: {driver_id}') from exc

    @staticmethod
    def _dependencies(entry):
        results = []
        for package, module, expected in entry['dependencies']:
            try:
                installed = metadata.version(package)
                found = importlib.util.find_spec(module) is not None
            except (metadata.PackageNotFoundError, ModuleNotFoundError, ImportError, ValueError):
                installed, found = None, False
            results.append({'package': package, 'required_version': expected,
                'installed_version': installed, 'available': found and installed == expected})
        return results

    def list(self):
        results = []
        for driver_id, entry in self._drivers.items():
            dependencies = self._dependencies(entry)
            results.append({'driver_id': driver_id, 'name': driver_id,
                'driver_version': entry['driver_version'], 'enabled': entry['enabled'],
                'disabled_reason': entry['disabled_reason'], 'dependencies': dependencies,
                'available': entry['enabled'] and all(dep['available'] for dep in dependencies),
                'simulation_available': entry['enabled'], 'read_only': True})
        return results

    def create(self, driver_id, config):
        entry = self._entry(driver_id)
        if not entry['enabled']:
            raise ConfigurationError(f'driver is disabled: {entry["disabled_reason"]}')
        # In-process simulators do not need hardware libraries. TCP simulation
        # still uses a real loopback socket and never supplies canned readings.
        if not isinstance(config, dict) or config.get('simulation') is not True:
            unavailable = [dep for dep in self._dependencies(entry) if not dep['available']]
            if unavailable:
                needed = ', '.join(f'{d["package"]}=={d["required_version"]}' for d in unavailable)
                raise DependencyError(f'driver dependencies missing or version mismatch: {needed}')
        return entry['factory'](config)
