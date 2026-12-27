-- Separate from the media storage schema, including its PRAGMA user_version.
BEGIN IMMEDIATE;
CREATE INDEX IF NOT EXISTS items_insight_time ON items(created_at,kind);
CREATE TABLE IF NOT EXISTS erp_state (
    id INTEGER PRIMARY KEY CHECK(id=1),
    first_day TEXT, last_day TEXT, synced_at TEXT, attempted_at TEXT,
    error TEXT, last_full_at TEXT
) STRICT;
CREATE TABLE IF NOT EXISTS erp_stores (
    store INTEGER PRIMARY KEY, name TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS erp_buckets (
    day TEXT NOT NULL, store INTEGER NOT NULL,
    minute INTEGER NOT NULL CHECK(minute BETWEEN -1 AND 1439),
    orders INTEGER NOT NULL, sales_cents INTEGER, paid INTEGER NOT NULL, received_cents INTEGER,
    PRIMARY KEY(day,store,minute)
) STRICT, WITHOUT ROWID;
-- The reporter reads the whole rolling history at once. Only counts and time buckets.
CREATE TABLE IF NOT EXISTS forecast_history (
    id INTEGER PRIMARY KEY CHECK(id=1), first_day TEXT NOT NULL,
    synced_at TEXT NOT NULL, payload BLOB NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS insight_reports (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('media','business')),
    end_at TEXT NOT NULL, generated_at TEXT NOT NULL, facts TEXT NOT NULL,
    payload TEXT NOT NULL, ai INTEGER NOT NULL CHECK(ai IN (0,1)),
    retrospective INTEGER NOT NULL, error TEXT, api_ref TEXT,
    UNIQUE(kind,end_at)
) STRICT;
CREATE TABLE IF NOT EXISTS insight_messages (
    id INTEGER PRIMARY KEY,
    report_id INTEGER NOT NULL REFERENCES insight_reports(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user','assistant')),
    content TEXT NOT NULL, created_at TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS insight_chat ON insight_messages(report_id,user_id,id);
CREATE TABLE IF NOT EXISTS insight_notes (
    day TEXT NOT NULL, days INTEGER NOT NULL, generated_at TEXT NOT NULL, as_of TEXT NOT NULL,
    payload TEXT NOT NULL, api_ref TEXT NOT NULL, PRIMARY KEY(day, days)
) STRICT;
COMMIT;
