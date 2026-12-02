"""Ledger operations. Every SQL statement is scoped by the authenticated tenant."""
import sqlite3
import uuid

from app import db
from app.auth import Principal

# Fields that define "the same financial event" for duplicate detection.
# Not compared: id, recorded_at, actor_id (a retry by another actor is still a retry).
CANONICAL_FIELDS = (
    "client_ref", "destination_client_ref", "kind", "amount_minor",
    "currency", "effective_date", "reversal_of", "reversal_reason",
)


def client_exists(conn: sqlite3.Connection, tenant_id: str, client_ref: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM clients WHERE tenant_id = ? AND client_ref = ?", (tenant_id, client_ref)
    ).fetchone() is not None


def find_by_external_id(conn, tenant_id: str, external_id: str):
    return conn.execute(
        "SELECT * FROM ledger_events WHERE tenant_id = ? AND external_id = ?", (tenant_id, external_id)
    ).fetchone()


def same_event(existing: sqlite3.Row, candidate: dict) -> bool:
    return all(existing[f] == candidate.get(f) for f in CANONICAL_FIELDS)


def insert_event(conn, principal: Principal, event: dict) -> str:
    event_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO ledger_events (tenant_id, id, external_id, client_ref, destination_client_ref,
               kind, amount_minor, currency, effective_date, recorded_at, actor_id,
               reversal_of, reversal_reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (principal.tenant_id, event_id, event["external_id"], event["client_ref"],
         event["destination_client_ref"], event["kind"], event["amount_minor"], event["currency"],
         event["effective_date"], db.utc_now(), principal.actor_id,
         event.get("reversal_of"), event.get("reversal_reason")),
    )
    return event_id


def record_event(conn, principal: Principal, row: dict) -> dict:
    """One row = one short write transaction: lookup -> compare or verify -> insert -> commit."""
    with db.write_transaction(conn):
        existing = find_by_external_id(conn, principal.tenant_id, row["external_id"])
        if existing is not None:
            if same_event(existing, row):
                return {"status": "duplicate", "id": existing["id"]}
            return {"status": "conflict", "code": "external_id_conflict",
                    "message": "external_id already used for a different event"}

        refs = [row["client_ref"]] + ([row["destination_client_ref"]] if row["destination_client_ref"] else [])
        if not all(client_exists(conn, principal.tenant_id, ref) for ref in refs):
            # Same message whether the ref is unknown or belongs to another tenant.
            return {"status": "rejected", "code": "client_not_found", "message": "Client not found"}

        return {"status": "created", "id": insert_event(conn, principal, row)}


# Signed postings for one client, derived from immutable events (never a stored balance).
# Branch 1: events where the client is the primary party (deposit +, everything else -).
# Branch 2: incoming transfer legs (+). A reversal flips the sign of both branches.
# Each branch filters on tenant/client/date separately so the two indexes can be used.
EVENT_COLUMNS = """id, external_id, kind, currency, effective_date, recorded_at, actor_id,
    client_ref, destination_client_ref, reversal_of, reversal_reason"""
REVERSAL_SIGN = "(CASE WHEN reversal_of IS NULL THEN 1 ELSE -1 END)"
POSTINGS_SQL = f"""
    SELECT {EVENT_COLUMNS},
           (CASE WHEN kind = 'deposit' THEN amount_minor ELSE -amount_minor END) * {REVERSAL_SIGN} AS delta_minor
    FROM ledger_events
    WHERE tenant_id = :tenant AND client_ref = :client AND effective_date <= :as_of
    UNION ALL
    SELECT {EVENT_COLUMNS}, amount_minor * {REVERSAL_SIGN} AS delta_minor
    FROM ledger_events
    WHERE tenant_id = :tenant AND destination_client_ref = :client AND effective_date <= :as_of
"""
NO_DATE_LIMIT = "9999-12-31"


def balances(conn, tenant_id: str, client_ref: str, as_of: str) -> list[dict]:
    """Per-currency sums through as_of (inclusive). One statement = one consistent snapshot.
    SUM over integers raises on 64-bit overflow instead of silently going to float."""
    rows = conn.execute(
        f"SELECT currency, SUM(delta_minor) AS balance_minor FROM ({POSTINGS_SQL}) "
        "GROUP BY currency ORDER BY currency",
        {"tenant": tenant_id, "client": client_ref, "as_of": as_of},
    ).fetchall()
    return [{"currency": r["currency"], "balance_minor": r["balance_minor"]} for r in rows]


def history(conn, tenant_id: str, client_ref: str, limit: int, offset: int) -> list[dict]:
    rows = conn.execute(
        f"SELECT * FROM ({POSTINGS_SQL}) ORDER BY effective_date DESC, id DESC LIMIT :limit OFFSET :offset",
        {"tenant": tenant_id, "client": client_ref, "as_of": NO_DATE_LIMIT, "limit": limit, "offset": offset},
    ).fetchall()
    return [dict(r) for r in rows]
