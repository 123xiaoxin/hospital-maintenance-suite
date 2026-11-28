"""Independent DA CACHE/DEVICE contract fixture; not a COM wire implementation."""
import asyncio
from copy import deepcopy

from ..drivers.base import ConfigurationError, DriverError
from .ua import safe_node


class ReadOnlyDA:
    version='0.3.0'
    protocol='opc_da_mock'

    def __init__(self,items,*,mode='mock',test_server_owned=True):
        if mode!='mock' or test_server_owned is not True:
            raise ConfigurationError('BLOCKED: isolated licensed DA server and COM dependency required')
        if not isinstance(items,dict) or len(items)>20:
            raise ConfigurationError('At most 20 explicit mock DA Item IDs')
        for item in items:
            if any(part in item.casefold() for part in ('_system','_internal','kepware','control','write','startdevice','stopdevice')):
                raise ConfigurationError('System/control Items forbidden')
        self._device=deepcopy(items)
        self._cache=deepcopy(items)
        self.connected=False
        self.available=True
        self.delay=0

    async def connect(self):
        if not self.available:raise DriverError('DA fixture unavailable')
        self.connected=True

    async def read(self,items,source='DEVICE',timeout=1):
        if source not in ('CACHE','DEVICE'):
            raise ConfigurationError('Read source must be CACHE or DEVICE')
        if not isinstance(items,list) or not 1<=len(items)<=20 or any(i not in self._device for i in items):
            raise ConfigurationError('Unconfirmed Item ID')
        if not self.connected or not self.available:raise DriverError('DA fixture disconnected')
        async with asyncio.timeout(timeout):
            await asyncio.sleep(self.delay)
            rows=[]
            for identifier in items:
                row=deepcopy((self._cache if source=='CACHE' else self._device)[identifier])
                code=row.get('source_status_code')
                if type(code) is not int or not 0<=code<=65535:raise ConfigurationError('Invalid DA quality word')
                row.update(quality={0xC0:'good',0x40:'uncertain'}.get(code&0xC0,'bad'),
                    source_status_code=code,server_timestamp=None,
                    native_tag=identifier,protocol='opc_da_mock',read_source=source,
                    sample_origin='SIMULATED',com_wire_status='BLOCKED')
                rows.append(row)
            if source=='DEVICE':
                for identifier in items:self._cache[identifier]=deepcopy(self._device[identifier])
            return rows

    async def disconnect(self):self.connected=False

    async def read_points(self, points):
        rows = await self.read([p['mapping']['item_id'] for p in points])
        return [dict(row, point_id=p['id']) for p, row in zip(points, rows)]

    async def health_check(self):
        return {'connected': self.connected, 'available': self.available,
                'simulation': True, 'com_wire_status': 'BLOCKED'}


class DAContractServer:
    """Test-only in-process fixtures; never activates a Windows COM server."""
    def __init__(self,items):self.adapter=ReadOnlyDA(items)
    def publish_fixture(self,item,value):
        if item not in self.adapter._device:raise KeyError(item)
        self.adapter._device[item]=deepcopy(value)
