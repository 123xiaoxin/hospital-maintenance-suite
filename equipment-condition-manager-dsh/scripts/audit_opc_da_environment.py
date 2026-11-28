"""Read-only COM registration/architecture audit; never adjusts DCOM/security."""
import json
import platform
from pathlib import Path
import struct
import sys
from importlib import util,metadata

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import ecm


def audit():
    packages={}
    for name in ('pywin32','OpenOPC-Python3x'):
        try:packages[name]=metadata.version(name)
        except metadata.PackageNotFoundError:packages[name]='ABSENT'
    registrations=[]
    import winreg
    # Exact known SIMULATION ProgIDs only. Production registrations are not probed or instantiated.
    for name in ('Matrikon.OPC.Simulation.1','Graybox.Simulator.1','OPCLabs.KitServer.2'):
        for bits,view in ((64,winreg.KEY_WOW64_64KEY),(32,winreg.KEY_WOW64_32KEY)):
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,name+'\\CLSID',0,winreg.KEY_READ|view) as key:
                    clsid=winreg.QueryValueEx(key,None)[0]
                registrations.append({'progid':name,'registry_view_bits':bits,'clsid':clsid,'registered':True})
            except FileNotFoundError:
                registrations.append({'progid':name,'registry_view_bits':bits,'registered':False})
    return {'status':'BLOCKED','os':platform.platform(),'python':platform.python_version(),
        'process_bits':struct.calcsize('P')*8,'architecture':platform.machine(),
        'dependencies':packages,'com_module_available':bool(util.find_spec('pythoncom')),
        'test_progid_registrations':registrations,
        'reasons':['No legal isolated OPC DA server and working COM dependency have been established',
                   'Real COM Item read/cache/device/quality/timestamp/recovery tests NOT TESTED'],
        'dcom_permissions':'NOT TESTED (no server activated; no Windows security changes)',
        'license_validation':'BLOCKED','com_objects_created':0,'security_settings_modified':False,
        'production_connections':0,'contract_fixture':'ecm.opc.da: CACHE/DEVICE mock only'}


if __name__=='__main__':
    report=audit()
    out=ROOT/'artifacts/v03-opc-20261014';out.mkdir(parents=True,exist_ok=True)
    (out/'opc-da-environment.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
