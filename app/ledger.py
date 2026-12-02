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


# "Unusually large" review thresholds in minor units (100,000 USD/EUR/GBP, 10,000,000 INR,
# 15,000,000 JPY). Flags are informational: this is a recording system, so a large but valid
# custodian-reported movement is still recorded. Flags are derived, never stored, so they cannot drift.
LARGE_AMOUNT_MINOR = {"USD": 10_000_000, "EUR": 10_000_000, "GBP": 10_000_000,
                      "INR": 1_000_000_000, "JPY": 15_000_000}


def flags_for(amount_minor: int, currency: str) -> list[str]:
    return ["large_amount"] if amount_minor >= LARGE_AMOUNT_MINOR[currency] else []


def large_amount_events(conn, tenant_id: str, limit: int, offset: int) -> list[dict]:
    """Tenant-wide review queue of large events (including reversals of them), newest recorded first.
    Conditions are built from the constant table above, never from request data."""
    conditions = " OR ".join("(currency = ? AND amount_minor >= ?)" for _ in LARGE_AMOUNT_MINOR)
    thresholds = [value for item in LARGE_AMOUNT_MINOR.items() for value in item]
    rows = conn.execute(
        "SELECT id, external_id, client_ref, destination_client_ref, kind, amount_minor, currency, "
        "effective_date, recorded_at, actor_id, reversal_of FROM ledger_events "
        f"WHERE tenant_id = ? AND ({conditions}) ORDER BY recorded_at DESC, id DESC LIMIT ? OFFSET ?",
        [tenant_id, *thresholds, limit, offset],
    ).fetchall()
    return [dict(r) for r in rows]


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


class LedgerError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def reverse_event(conn, principal: Principal, event_id: str, external_id: str,
                  effective_date: str, reason: str) -> dict:
    """Append an exact inverse of an event. All checks + insert in one write transaction."""
    with db.write_transaction(conn):
        original = conn.execute(
            "SELECT * FROM ledger_events WHERE tenant_id = ? AND id = ?", (principal.tenant_id, event_id)
        ).fetchone()
        if original is None:  # also the answer for another tenant's event id
            raise LedgerError(404, "Event not found")

        candidate = {
            "external_id": external_id,
            "client_ref": original["client_ref"],
            "destination_client_ref": original["destination_client_ref"],
            "kind": original["kind"],
            "amount_minor": original["amount_minor"],
            "currency": original["currency"],
            "effective_date": effective_date,
            "reversal_of": event_id,
            "reversal_reason": reason,
        }
        # Idempotency first, so an identical retry still succeeds after the original is reversed.
        existing = find_by_external_id(conn, principal.tenant_id, external_id)
        if existing is not None:
            if same_event(existing, candidate):
                return {"status": "duplicate", "id": existing["id"], "reversal_of": event_id}
            raise LedgerError(409, "external_id already used for a different event")

        if original["reversal_of"] is not None:
            raise LedgerError(409, "A reversal cannot be reversed")
        if effective_date < original["effective_date"]:  # ISO dates compare correctly as text
            raise LedgerError(422, "Reversal date cannot be before the original effective date")
        already = conn.execute(
            "SELECT 1 FROM ledger_events WHERE tenant_id = ? AND reversal_of = ?", (principal.tenant_id, event_id)
        ).fetchone()
        if already is not None:
            raise LedgerError(409, "Event is already reversed")

        return {"status": "created", "id": insert_event(conn, principal, candidate), "reversal_of": event_id}


# Signed postings for one client, derived from immutable events (never a stored balance).
# Branch 1: events where the client is the primary party (deposit +, everything else -).
# Branch 2: incoming transfer legs (+). A reversal flips the sign of both branches.
# Each branch filters on tenant/client/date separately so the two indexes can be used.
EVENT_COLUMNS = """id, external_id, kind, currency, effective_date, recorded_at, actor_id,
    client_ref, destination_client_ref, reversal_of, reversal_reason"""
REVERSAL_SIGN = "(CASE WHEN reversal_of IS NULL THEN 1 ELSE -1 END)"
# bucket is used by the monthly summary: deposit/incoming transfer = inflow,
# withdrawal/outgoing transfer = outflow, fee = fee.
POSTINGS_SQL = f"""
    SELECT {EVENT_COLUMNS},
           (CASE WHEN kind = 'deposit' THEN amount_minor ELSE -amount_minor END) * {REVERSAL_SIGN} AS delta_minor,
           (CASE kind WHEN 'deposit' THEN 'inflow' WHEN 'fee' THEN 'fee' ELSE 'outflow' END) AS bucket
    FROM ledger_events
    WHERE tenant_id = :tenant AND client_ref = :client
      AND effective_date >= :from_date AND effective_date <= :to_date
    UNION ALL
    SELECT {EVENT_COLUMNS}, amount_minor * {REVERSAL_SIGN} AS delta_minor, 'inflow' AS bucket
    FROM ledger_events
    WHERE tenant_id = :tenant AND destination_client_ref = :client
      AND effective_date >= :from_date AND effective_date <= :to_date
"""
MIN_DATE, MAX_DATE = "0000-01-01", "9999-12-31"


def balances(conn, tenant_id: str, client_ref: str, as_of: str) -> list[dict]:
    """Per-currency sums through as_of (inclusive). One statement = one consistent snapshot.
    SUM over integers raises on 64-bit overflow instead of silently going to float."""
    rows = conn.execute(
        f"SELECT currency, SUM(delta_minor) AS balance_minor FROM ({POSTINGS_SQL}) "
        "GROUP BY currency ORDER BY currency",
        {"tenant": tenant_id, "client": client_ref, "from_date": MIN_DATE, "to_date": as_of},
    ).fetchall()
    return [{"currency": r["currency"], "balance_minor": r["balance_minor"]} for r in rows]


def history(conn, tenant_id: str, client_ref: str, limit: int, offset: int) -> list[dict]:
    rows = conn.execute(
        f"SELECT {EVENT_COLUMNS}, delta_minor FROM ({POSTINGS_SQL}) "
        "ORDER BY effective_date DESC, id DESC LIMIT :limit OFFSET :offset",
        {"tenant": tenant_id, "client": client_ref, "from_date": MIN_DATE, "to_date": MAX_DATE,
         "limit": limit, "offset": offset},
    ).fetchall()
    return [{**dict(r), "flags": flags_for(abs(r["delta_minor"]), r["currency"])} for r in rows]


def export_rows(conn, tenant_id: str, client_ref: str, from_date: str, to_date: str, max_rows: int) -> list[dict]:
    """Oldest first. Fetches max_rows + 1 so the caller can tell the export was too large."""
    rows = conn.execute(
        f"SELECT {EVENT_COLUMNS}, delta_minor FROM ({POSTINGS_SQL}) ORDER BY effective_date, id LIMIT :limit",
        {"tenant": tenant_id, "client": client_ref, "from_date": from_date, "to_date": to_date,
         "limit": max_rows + 1},
    ).fetchall()
    return [dict(r) for r in rows]


def monthly_summary(conn, tenant_id: str, client_ref: str, first_day: str, last_day: str) -> list[dict]:
    """Correction-adjusted activity per currency, aggregated in SQL on the indexed date range
    (no strftime on the column, no loading the ledger into Python). A reversal reduces the
    bucket of the event it reverses, so a later-month reversal can make a bucket negative.
    net_change = inflow - outflow - fee = sum of signed deltas."""
    rows = conn.execute(
        f"""SELECT currency,
               SUM(CASE WHEN bucket = 'inflow'  THEN  delta_minor ELSE 0 END) AS inflow_minor,
               SUM(CASE WHEN bucket = 'outflow' THEN -delta_minor ELSE 0 END) AS outflow_minor,
               SUM(CASE WHEN bucket = 'fee'     THEN -delta_minor ELSE 0 END) AS fee_minor,
               SUM(delta_minor) AS net_change_minor
            FROM ({POSTINGS_SQL}) GROUP BY currency ORDER BY currency""",
        {"tenant": tenant_id, "client": client_ref, "from_date": first_day, "to_date": last_day},
    ).fetchall()
    return [dict(r) for r in rows]
