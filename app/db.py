"""SQLite schema, connections and transaction helpers.

Rules: one connection per request (never shared), foreign keys ON on every
connection, explicit transactions (isolation_level=None + BEGIN IMMEDIATE).
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    tenant_id   TEXT NOT NULL,
    client_ref  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (tenant_id, client_ref)
);

CREATE TABLE IF NOT EXISTS ledger_events (
    tenant_id              TEXT NOT NULL,
    id                     TEXT NOT NULL,
    external_id            TEXT NOT NULL,
    client_ref             TEXT NOT NULL,
    destination_client_ref TEXT,
    kind                   TEXT NOT NULL
        CHECK (kind IN ('deposit', 'withdrawal', 'fee', 'transfer')),
    amount_minor           INTEGER NOT NULL
        CHECK (typeof(amount_minor) = 'integer'
               AND amount_minor > 0 AND amount_minor <= 1000000000000),
    currency               TEXT NOT NULL
        CHECK (currency IN ('USD', 'EUR', 'GBP', 'INR', 'JPY')),
    effective_date         TEXT NOT NULL
        CHECK (effective_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    recorded_at            TEXT NOT NULL,
    actor_id               TEXT NOT NULL,
    reversal_of            TEXT,
    reversal_reason        TEXT,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, external_id),
    UNIQUE (tenant_id, reversal_of),
    FOREIGN KEY (tenant_id, client_ref) REFERENCES clients (tenant_id, client_ref),
    FOREIGN KEY (tenant_id, destination_client_ref) REFERENCES clients (tenant_id, client_ref),
    FOREIGN KEY (tenant_id, reversal_of) REFERENCES ledger_events (tenant_id, id),
    CHECK ((kind = 'transfer' AND destination_client_ref IS NOT NULL
                              AND destination_client_ref <> client_ref)
        OR (kind <> 'transfer' AND destination_client_ref IS NULL)),
    CHECK ((reversal_of IS NULL AND reversal_reason IS NULL)
        OR (reversal_of IS NOT NULL AND reversal_reason IS NOT NULL
            AND length(trim(reversal_reason)) > 0)),
    CHECK (reversal_of IS NULL OR reversal_of <> id)
);

CREATE INDEX IF NOT EXISTS ix_events_client
    ON ledger_events (tenant_id, client_ref, effective_date);
CREATE INDEX IF NOT EXISTS ix_events_destination
    ON ledger_events (tenant_id, destination_client_ref, effective_date);

CREATE TRIGGER IF NOT EXISTS ledger_events_no_update
BEFORE UPDATE ON ledger_events
BEGIN SELECT RAISE(ABORT, 'ledger_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS ledger_events_no_delete
BEFORE DELETE ON ledger_events
BEGIN SELECT RAISE(ABORT, 'ledger_events is append-only'); END;
"""


def connect(db_path: str, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    # isolation_level=None: Python never opens transactions implicitly; we do it explicitly.
    # check_same_thread=False: FastAPI may open, use and close one request's connection on
    # different worker threads. Safe because a connection is never shared between requests
    # and one request uses it one step at a time (never concurrently).
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=busy_timeout_ms / 1000,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    return conn


def init_db(db_path: str) -> None:
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE takes the write lock up front, so a check-then-insert
    inside this block cannot race another writer acting on a stale read."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
