"""The database itself rejects bad data, even if application code were bypassed."""
import sqlite3
import threading

import pytest

from app import db
from tests.conftest import bulk, tx

INSERT = """INSERT INTO ledger_events (tenant_id, id, external_id, client_ref, destination_client_ref,
    kind, amount_minor, currency, effective_date, recorded_at, actor_id, reversal_of, reversal_reason)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'now', 'x', ?, ?)"""


def raw_insert(db_path, *, tenant="tenant-a", id="E-1", ext="X-1", client="C-001", dest=None,
               kind="deposit", amount=100, currency="USD", date="2026-01-10", rev=None, reason=None):
    conn = db.connect(db_path)  # foreign_keys=ON, like the app
    try:
        conn.execute(INSERT, (tenant, id, ext, client, dest, kind, amount, currency, date, rev, reason))
    finally:
        conn.close()


@pytest.mark.parametrize("kwargs", [
    {"client": "B-ONLY"},                              # cross-tenant client FK
    {"kind": "transfer", "dest": "B-ONLY"},            # cross-tenant destination FK
    {"kind": "transfer", "dest": "C-001"},             # self transfer
    {"kind": "transfer"},                              # transfer without destination
    {"dest": "C-002"},                                 # deposit with destination
    {"amount": 0}, {"amount": 1.5}, {"amount": 10**12 + 1},
    {"currency": "XYZ"},
    {"rev": "E-404", "reason": "x"},                   # reversal of nonexistent event
    {"rev": None, "reason": "x"},                      # reason without target
])
def test_constraints_reject_bad_rows(seeded, db_path, kwargs):
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(db_path, **kwargs)


def test_unique_external_id_per_tenant(seeded, db_path):
    raw_insert(db_path)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(db_path, id="E-2")
    raw_insert(db_path, tenant="tenant-b", id="E-2")  # same external id, other tenant: fine


def test_connection_can_move_between_threads(db_path):
    """Regression: FastAPI may open a yield-dependency's connection, run the endpoint and close
    the connection on different worker threads. Found by the external acceptance suite (500s
    under concurrent HTTP requests). One request still uses its connection one step at a time."""
    db.init_db(db_path)
    conn = db.connect(db_path)
    errors = []

    def use_then_close():
        try:
            conn.execute("SELECT COUNT(*) FROM clients").fetchone()
            conn.close()
        except Exception as exc:  # pragma: no cover - only on regression
            errors.append(exc)

    worker = threading.Thread(target=use_then_close)
    worker.start()
    worker.join(timeout=10)
    assert errors == []


def test_every_connection_enforces_foreign_keys(db_path):
    db.init_db(db_path)
    conn = db.connect(db_path)
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


@pytest.mark.parametrize("sql", ["UPDATE ledger_events SET amount_minor = 1", "DELETE FROM ledger_events"])
def test_events_are_append_only(seeded, db_path, sql):
    bulk(seeded, [tx("T-1")])
    conn = db.connect(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)
    finally:
        conn.close()
