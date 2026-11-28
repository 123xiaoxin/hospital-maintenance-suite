"""Owned encrypted OPC server, deterministic values and local-only fault fixtures."""
import asyncio
from datetime import datetime, timedelta, timezone

from scripts.opc_lab_server import OPCLabServer
from ..drivers.opc_ua import _library

LAB_TAGS=('LabValueA','LabValueB','LabValueC','LabValueD','LabValueE')
SCENARIOS=('normal','zero','bad','uncertain','freeze','out_of_order','disconnect','timeout','storage_failure')


class DynamicLabServer(OPCLabServer):
    def __init__(self,directory,port=0,period=1):
        super().__init__(directory,port,secure=True)
        if type(period) not in (int,float) or not .2<=period<=10:
            raise ValueError('Test publishing period must be .2..10 seconds')
        self.period=period
        self.scenario='normal'
        self.sequence=0
        self._generator=None
        self._stopping=False
        self._last_tick=None

    async def start(self):
        await super().start()
        create_session=self.server.iserver.create_session
        def local_session(*args,**kwargs):
            session=create_session(*args,**kwargs)
            original_read=session.read
            async def read_with_fixture_delay(params):
                if self.scenario=='timeout':await asyncio.sleep(3)
                return await original_read(params)
            session.read=read_with_fixture_delay
            return session
        self.server.iserver.create_session=local_session
        ua=_library().ua
        namespace=self.nodes['Scalar'].nodeid.NamespaceIndex
        root=self.server.get_node(self.root_node_id)
        for name in LAB_TAGS:
            self.nodes[name]=await root.add_variable(ua.NodeId('ECM.V03.'+name,namespace),name,
                                                      ua.Variant(0.0,ua.VariantType.Float))
        self.nodes['Int16']=await root.add_variable(ua.NodeId('ECM.V03.Int16',namespace),'Int16',ua.Variant(0,ua.VariantType.Int16))
        self.config.update(laboratory_owned=True,
                           confirmed_node_ids=[self.nodes[name].nodeid.to_string() for name in (*LAB_TAGS,'False','Int16')])
        self._stopping=False
        await self.tick()
        self._generator=asyncio.create_task(self._generate(),name='ecm-opc-lab-generator')
        return self

    async def tick(self):
        if self.scenario=='freeze':return
        ua=_library().ua
        self.sequence+=1
        timestamp=datetime.now(timezone.utc)
        source_time=timestamp-timedelta(seconds=30) if self.scenario=='out_of_order' else timestamp
        code=ua.StatusCodes.BadSensorFailure if self.scenario=='bad' else (
            ua.StatusCodes.UncertainLastUsableValue if self.scenario=='uncertain' else ua.StatusCodes.Good)
        values=[18.0+(self.sequence%11)/10,45.0+(self.sequence%7),float((self.sequence*7)%101),
                float(self.sequence%2),float((self.sequence//2)%2)]
        if self.scenario=='zero':values=[0.0]*5
        for name,value in zip(LAB_TAGS,values):
            await self.nodes[name].write_value(ua.DataValue(ua.Variant(value,ua.VariantType.Float),
                StatusCode=ua.StatusCode(code),SourceTimestamp=source_time,ServerTimestamp=timestamp))
        await self.nodes['False'].write_value(ua.DataValue(ua.Variant(False,ua.VariantType.Boolean),
            StatusCode=ua.StatusCode(code),SourceTimestamp=source_time,ServerTimestamp=timestamp))
        await self.nodes['Int16'].write_value(ua.DataValue(ua.Variant(0 if self.scenario=='zero' else self.sequence%32768,ua.VariantType.Int16),
            StatusCode=ua.StatusCode(code),SourceTimestamp=source_time,ServerTimestamp=timestamp))
        self._last_tick=timestamp.isoformat()

    async def _generate(self):
        while not self._stopping:
            await asyncio.sleep(self.period)
            await self.tick()

    async def set_scenario(self,scenario):
        if scenario not in SCENARIOS:raise ValueError('Unknown isolated fixture scenario')
        self.scenario=scenario
        if scenario=='disconnect':
            await self.stop()
        elif self.server is None:
            self.scenario=scenario
            await self.start()
        else:
            await self.tick()
        return {'scenario':scenario,'server_running':self.server is not None,'SIMULATED':True}

    async def stop(self):
        self._stopping=True
        task,self._generator=self._generator,None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        await super().stop()
