"""Additive v2 migration; the original measurement tables remain authoritative."""

SCHEMA_V02 = '''
CREATE TABLE IF NOT EXISTS topology_nodes(
 id TEXT PRIMARY KEY, source_key TEXT NOT NULL, external_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN('interface','gateway','channel','controller','equipment','point')),
 name TEXT NOT NULL, manufacturer TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
 address TEXT NOT NULL DEFAULT '', interface_id TEXT NOT NULL DEFAULT '', protocol TEXT NOT NULL DEFAULT '',
 mode TEXT NOT NULL CHECK(mode IN('simulation','offline','known_protocol','registered')),
 identification_status TEXT NOT NULL CHECK(identification_status IN('identified','unknown')),
 confirmed INTEGER NOT NULL DEFAULT 0 CHECK(confirmed IN(0,1)),
 device_id TEXT UNIQUE REFERENCES monitoring_devices(id), point_id TEXT UNIQUE REFERENCES measurement_points(id),
 metadata TEXT NOT NULL DEFAULT '{}', evidence TEXT NOT NULL DEFAULT '[]',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(source_key,external_id));
CREATE INDEX IF NOT EXISTS topology_nodes_kind ON topology_nodes(kind,source_key);
CREATE TABLE IF NOT EXISTS topology_relationships(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES topology_nodes(id),
 target_id TEXT NOT NULL REFERENCES topology_nodes(id),
 relation_type TEXT NOT NULL CHECK(relation_type IN('connected_to','contains','controls','has_point')),
 confirmation_status TEXT NOT NULL CHECK(confirmation_status IN('unconfirmed','confirmed','unknown')),
 evidence TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 CHECK(source_id<>target_id), UNIQUE(source_id,target_id,relation_type));
CREATE TABLE IF NOT EXISTS discovery_batches(
 id TEXT PRIMARY KEY, source_key TEXT NOT NULL, provider_id TEXT NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN('simulation','offline','known_protocol')),
 discovered_at TEXT NOT NULL, raw_evidence TEXT NOT NULL, result TEXT NOT NULL,
 created_at TEXT NOT NULL, adopted_at TEXT, adoption_result TEXT);
CREATE INDEX IF NOT EXISTS discovery_batches_source ON discovery_batches(source_key,discovered_at);
CREATE TABLE IF NOT EXISTS discovery_records(
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES discovery_batches(id), external_id TEXT NOT NULL,
 kind TEXT NOT NULL, payload TEXT NOT NULL,
 candidate_status TEXT NOT NULL DEFAULT 'pending' CHECK(candidate_status IN('pending','adopted')),
 adopted_node_id TEXT REFERENCES topology_nodes(id), created_at TEXT NOT NULL,
 UNIQUE(batch_id,external_id));
CREATE TABLE IF NOT EXISTS ecm_simulation_runtime(
 site_id TEXT PRIMARY KEY, running INTEGER NOT NULL CHECK(running IN(0,1)),
 started_at TEXT, last_update TEXT NOT NULL);
'''


def migrate_v02(store):
    """Run all DDL and the initial legacy projection in one transaction."""
    from .storage import utc_now
    from .topology import Topology
    with store.transaction():
        for statement in SCHEMA_V02.split(';'):
            if statement.strip():
                store.db.execute(statement)
        if not store.db.execute('SELECT 1 FROM schema_versions WHERE version=2').fetchone():
            Topology(store).project_legacy()
            store.db.execute('INSERT INTO schema_versions VALUES(2,?)', (utc_now(),))
