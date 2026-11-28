"""Read only the local Windows configuration and enumerate unopened serial ports."""
import ipaddress
import json
import os
import subprocess


# A fixed script: no addresses, user strings, remote CIM sessions or probes are
# interpolated. Get-Net* queries the local Windows configuration only.
WINDOWS_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$adapters = @(Get-NetAdapter -IncludeHidden)
$addresses = @(Get-NetIPAddress)
$configurations = @(Get-NetIPConfiguration -All)
$result = @($adapters | ForEach-Object {
    $adapter = $_
    $config = $configurations | Where-Object InterfaceIndex -eq $adapter.ifIndex | Select-Object -First 1
    [pscustomobject]@{
        interface_index = [int]$adapter.ifIndex
        name = [string]$adapter.Name
        description = [string]$adapter.InterfaceDescription
        status = [string]$adapter.Status
        mac_address = [string]$adapter.MacAddress
        addresses = @($addresses | Where-Object InterfaceIndex -eq $adapter.ifIndex | ForEach-Object {
            [pscustomobject]@{ip = [string]$_.IPAddress; prefix_length = [int]$_.PrefixLength; state = [string]$_.AddressState}
        })
        gateways = @($config.IPv4DefaultGateway.NextHop) + @($config.IPv6DefaultGateway.NextHop)
    }
})
ConvertTo-Json -InputObject $result -Depth 6 -Compress
'''


def _windows_network(runner=subprocess.run):
    completed = runner(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', WINDOWS_SCRIPT],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
    raw = json.loads(completed.stdout.lstrip('\ufeff'))
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        raise ValueError('Windows 网卡结果格式无效')
    network = []
    for adapter in raw:
        addresses = []
        for entry in adapter.get('addresses') or []:
            try:
                address = ipaddress.ip_address(entry['ip'].split('%', 1)[0])
                prefix = int(entry['prefix_length'])
                mask = str(ipaddress.ip_network(f'{address}/{prefix}', strict=False).netmask)
            except (ValueError, KeyError, TypeError):
                continue
            addresses.append({'ip': entry['ip'], 'prefix_length': prefix, 'netmask': mask,
                              'family': f'IPv{address.version}', 'state': entry.get('state', '')})
        gateways = [item for item in adapter.get('gateways') or [] if isinstance(item, str) and item]
        primary = next((item for item in addresses if item['family'] == 'IPv4'), addresses[0] if addresses else {})
        network.append({'id': f'windows:if:{adapter["interface_index"]}',
                        'interface_index': adapter['interface_index'], 'name': adapter.get('name', ''),
                        'description': adapter.get('description', ''), 'status': adapter.get('status', 'Unknown'),
                        'ip': primary.get('ip', ''), 'netmask': primary.get('netmask', ''),
                        'gateway': gateways[0] if gateways else '', 'gateways': gateways,
                        'addresses': addresses, 'mac_address': adapter.get('mac_address', ''),
                        'source': 'windows_local_configuration', 'network_scanned': False})
    return network


def local_interfaces(runner=None, serial_enumerator=None):
    result = {'network': [], 'serial': [], 'errors': [], 'network_scanned': False,
              'industrial_traffic_sent': False}
    if os.name == 'nt' or runner is not None:
        try:
            result['network'] = _windows_network(runner or subprocess.run)
        except subprocess.CalledProcessError as exc:
            details = (exc.stderr or '').strip().splitlines()
            message = details[0][:500] if details else 'Windows 本机配置查询被拒绝，请检查本机读取权限'
            result['errors'].append({'provider': 'windows_network', 'message': f'本机网卡读取失败：{message}'})
        except subprocess.TimeoutExpired:
            result['errors'].append({'provider': 'windows_network', 'message': '本机网卡配置读取超时'})
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            result['errors'].append({'provider': 'windows_network', 'message': f'本机网卡读取失败：{exc}'})
    else:
        result['errors'].append({'provider': 'windows_network', 'message': '此本机接口提供器仅支持 Windows'})
    try:
        if serial_enumerator is None:
            from serial.tools.list_ports import comports
            serial_enumerator = comports
        for port in serial_enumerator():
            result['serial'].append({'id': f'serial:{port.device}', 'name': port.device,
                                     'port': port.device, 'description': port.description or '',
                                     'hwid': port.hwid or '', 'status': 'available_unopened',
                                     'opened': False, 'traffic_sent': False})
    except (ImportError, OSError, ValueError) as exc:
        result['errors'].append({'provider': 'serial_ports', 'message': f'串口枚举不可用（需 pyserial==3.5）：{exc}'})
    return result
