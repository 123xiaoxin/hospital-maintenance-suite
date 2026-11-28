"""Read-only inventory of each registered device and the points active on its current diagram."""
import unit_map


def inventory_summary(store, ecm, external_snapshot=None):
    # Reuse the current transaction if the caller is already reading or writing.
    # All local device and point counts belong to the same SQLite snapshot.
    store.db.execute('SAVEPOINT inventory_summary')
    try:
        catalog = unit_map.devices(store, ecm, external_snapshot=external_snapshot)
        local_status = {'local:' + d['id']: d.get('status') for d in store.state()['state']['devices']}
        local_status.update(store.db.execute('SELECT device_id,status FROM inventory_ecm_status'))
        devices = []
        totals = {'devices': 0, 'withFault': 0, 'total': 0, **dict.fromkeys(unit_map.STATUSES, 0)}
        for asset in catalog['devices']:
            mode = asset.get('ecmMode')
            if asset['source'] == 'ecm' and mode and mode.strip().casefold() == 'simulation':
                continue
            # Directory membership was resolved above; only the local point projection is needed.
            view = unit_map._view(store, asset['id'])
            counts = dict.fromkeys(unit_map.STATUSES, 0)
            for point in view['points']:
                counts[point['status']] += 1
            row = {key: asset[key] for key in ('id', 'name', 'code', 'location', 'source')}
            status = local_status.get(asset['id'], asset.get('status'))
            if status:
                row['status'] = status
            row.update(type=view['type'], air=view['air'], cabinet=view['cabinet'], total=len(view['points']),
                       cached=asset.get('cached', False), ecmMode=mode,
                       offline=asset['source'] == 'ecm' and asset.get('cached', False),
                       **counts)
            devices.append(row)
            totals['devices'] += 1
            totals['withFault'] += int(counts['fault'] > 0)
            totals['total'] += row['total']
            for status, count in counts.items():
                totals[status] += count
        return {'devices': devices, 'totals': totals, 'ecmUnavailable': catalog['ecmUnavailable']}
    finally:
        store.db.execute('RELEASE inventory_summary')
