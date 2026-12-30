import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.getenv("DATABASE_PATH", "./cascadia.db")

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS members (
 tenant_id TEXT NOT NULL,
 member_id TEXT NOT NULL,
 first_name TEXT, last_name TEXT, sex TEXT, birth_year INTEGER,
 preferred_language TEXT, phone TEXT, phone_valid INTEGER NOT NULL DEFAULT 0,
 care_manager TEXT, risk_score REAL, open_gaps TEXT NOT NULL DEFAULT '[]',
 last_contact_at TEXT, last_contact_outcome TEXT,
 outreach_consent TEXT NOT NULL DEFAULT 'unknown', deceased_date TEXT,
 snapshot_date TEXT, source_updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY (tenant_id, member_id)
);
CREATE INDEX IF NOT EXISTS idx_members_manager ON members(tenant_id, care_manager);
CREATE INDEX IF NOT EXISTS idx_members_consent ON members(tenant_id, outreach_consent, deceased_date);
CREATE TABLE IF NOT EXISTS ingest_files (
 tenant_id TEXT NOT NULL, sha256 TEXT NOT NULL, filename TEXT NOT NULL,
 record_count INTEGER NOT NULL, status TEXT NOT NULL,
 ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY (tenant_id, sha256)
);
CREATE TABLE IF NOT EXISTS claims (
 tenant_id TEXT NOT NULL, claim_key TEXT NOT NULL, member_id TEXT NOT NULL,
 code TEXT NOT NULL, service_date TEXT, received_date TEXT, note TEXT,
 PRIMARY KEY (tenant_id, claim_key)
);
CREATE TABLE IF NOT EXISTS outcomes (
 tenant_id TEXT NOT NULL, outcome_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
 member_id TEXT NOT NULL, outcome TEXT NOT NULL, notes TEXT,
 actor TEXT, occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY (tenant_id, outcome_id), UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_outcomes_member ON outcomes(tenant_id, member_id, occurred_at);
CREATE TABLE IF NOT EXISTS ingest_runs (
 run_id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL,
 started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT,
 files_seen INTEGER NOT NULL DEFAULT 0, files_skipped INTEGER NOT NULL DEFAULT 0,
 records_processed INTEGER NOT NULL DEFAULT 0, claims_processed INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'running', error TEXT
);
"""

@contextmanager
def connect(path=None):
    conn = sqlite3.connect(path or DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db(path=None):
    with connect(path) as conn:
        conn.executescript(SCHEMA)
