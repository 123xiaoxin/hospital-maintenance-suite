"""Additive metadata migration; existing telemetry rows are never rewritten."""
from .storage import utc_now

SCHEMA = '''
CREATE TABLE IF NOT EXISTS source_imports(
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL UNIQUE REFERENCES discovery_batches(id),
 adapter_id TEXT NOT NULL, file_name TEXT NOT NULL, file_hash TEXT NOT NULL,
 encoding TEXT NOT NULL, source_version TEXT NOT NULL, status TEXT NOT NULL,
 stats TEXT NOT NULL, warnings TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS point_semantics(
 point_id TEXT NOT NULL, version INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN('UNVERIFIED','REVIEWED','VERIFIED')),
 semantic_key TEXT, quantity TEXT NOT NULL, unit TEXT NOT NULL,
 reviewer TEXT NOT NULL, evidence TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(point_id,version),
 FOREIGN KEY(point_id,version) REFERENCES point_mappings(point_id,version));
CREATE TABLE IF NOT EXISTS reading_metadata(
 reading_id TEXT PRIMARY KEY REFERENCES readings(id) ON DELETE CASCADE,
 raw_type TEXT NOT NULL, source_timestamp TEXT, sample_origin TEXT NOT NULL,
 semantic_status TEXT NOT NULL, semantic_key TEXT, native_tag TEXT NOT NULL,
 error TEXT NOT NULL);
'''


def migrate(store):
    with store.transaction():
        for statement in SCHEMA.split(';'):
            if statement.strip():
                store.db.execute(statement)
        store.db.execute('INSERT OR IGNORE INTO schema_versions VALUES(3,?)', (utc_now(),))
