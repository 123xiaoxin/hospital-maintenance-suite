"""Bind existing engineering identities to a test fixture, never a field endpoint."""
from copy import deepcopy
from ..acquisition import ReadSession
from ..opc.da import ReadOnlyDA


async def read_fixture(bindings, fixtures):
    """Return normalized simulated samples; do not persist or modify engineering assets.

    The fixture type and Item IDs describe only the laboratory source.  They do not
    establish how the original controller represents or exposes a point.
    """
    if len(bindings) != 5 or len({b['id'] for b in bindings}) != 5:
        raise ValueError('Exactly five distinct engineering points are required')
    if len({b['mapping']['mapping_id'] for b in bindings}) != 5:
        raise ValueError('Mapping identities must be distinct')
    points = deepcopy(bindings)
    source = 'H3-INDEPENDENT-TEST-SOURCE'
    for point in points:
        item = point['mapping']['item_id']
        if item not in fixtures or not item.startswith('fixture-'):
            raise ValueError('Only explicit local fixture identifiers are admitted')
        point['source_id'] = source
    if len({p['mapping']['item_id'] for p in points}) != 5 or set(fixtures) != {p['mapping']['item_id'] for p in points}:
        raise ValueError('Fixture whitelist must match exactly')
    session = ReadSession(ReadOnlyDA(fixtures), points, source, 'opc_da_mock')
    await session.connect()
    try:
        return await session.read_points([p['id'] for p in points])
    finally:
        await session.disconnect()
