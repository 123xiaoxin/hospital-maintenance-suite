"""Siemens/Kepware fixture built through the same vendor CSV parser as imports."""
import csv
import io
from ..drivers.base import utc_now
from ..honeywell.simulation import site_identity


def discover_siemens(config):
    from .importers import parse_kepware
    site = site_identity(config.get('site_id', 'siemens-demo'))
    source_key = 'simulation:' + site
    proof = [{'kind': 'simulation', 'reference': f'Siemens/Kepware/WinCC fixture {site}; not production'}]
    records, relationships, points = [], [], []
    for index, group in [(1, 'LabUnitA'), (2, 'LabUnitB')]:
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(['Tag Name', 'Address', 'Data Type', 'Client Access', 'Scan Rate', 'Eng. Units', 'Description'])
        writer.writerows([
            ['LabFloat100', 'VD100', 'Float', 'Read Only', '1000', '', '模拟原始 Float；未确认物理语义'],
            ['FanState', 'M1.1', 'Boolean', 'Read Only', '1000', '', '模拟布尔；未确认状态语义'],
            ['Word200', 'VW200', 'Short', 'Read Only', '1000', '', '模拟整数；未确认物理语义'],
            ['ZeroValue', 'VD104', 'Float', 'Read Only', '1000', '', '模拟零值；不得按缺失处理'],
        ])
        result = parse_kepware({'source_key': source_key, 'content': stream.getvalue(),
                               'file_name': f'simulated-kepware-{index}.csv',
                               'context': {'channel': f'SimChannel{index}', 'controller': f'SIM-PLC-{index}',
                                           'tag_group': group, 'equipment': group}})
        for record in result['records']:
            record['protocol'] = 'simulation'
            record['metadata'].update(simulation=True, site_id=site, scenario='siemens',
                                      logical_only=record['kind'] == 'equipment',
                                      hardware_verified=False)
            if record['kind'] == 'equipment':
                record['metadata'].update(equipment_id=record['external_id'],
                                          driver_id='simulation_site', display_group=group)
            if record['kind'] == 'controller':
                record.update(manufacturer='Siemens', model='S7-200 SMART CPU SR30（模拟）')
            record['evidence'] = proof
            records.append(record)
        relationships.extend(result['relationships'])
        points.extend(result['points'])
        controller = next(r for r in result['records'] if r['kind'] == 'controller')
        equipment = next(r for r in result['records'] if r['kind'] == 'equipment')
        relationships.append({'source_external_id': controller['external_id'],
                              'target_external_id': equipment['external_id'], 'relation_type': 'controls',
                              'confirmation_status': 'unconfirmed', 'evidence': proof,
                              'metadata': {'relationship_kind': 'simulation_fixture_binding', 'physical_link_verified': False}})
    channels = [r for r in records if r['kind'] == 'channel']
    records.insert(0, {'external_id': 'kepware-server', 'kind': 'gateway', 'name': 'Kepware / OPC DA（模拟服务）',
                      'protocol': 'simulation', 'identification_status': 'identified', 'evidence': proof,
                      'metadata': {'simulation': True, 'site_id': site, 'prog_id': 'Kepware.KEPServerEX.V6',
                                   'hardware_verified': False, 'opc_ua_enabled_on_site': 'unknown'}})
    for channel in channels:
        relationships.append({'source_external_id': 'kepware-server', 'target_external_id': channel['external_id'],
                              'relation_type': 'contains', 'confirmation_status': 'unconfirmed', 'evidence': proof,
                              'metadata': {'relationship_kind': 'opc_group'}})
    return {'source_key': source_key, 'provider_id': 'simulation_siemens', 'mode': 'simulation',
            'discovered_at': utc_now(), 'records': records, 'relationships': relationships,
            'points': points, 'samples': [], 'raw_evidence': {'site_id': site, 'simulated': True,
                'fixture_version': 1, 'parser': 'kepware_csv', 'network_scanned': False,
                'hardware_verified': False, 'source_system': 'Siemens/Kepware/WinCC laboratory fixture'}}
