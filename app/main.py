"""App factory and HTTP routes."""
import sqlite3
from collections import Counter
from datetime import datetime, timezone

from fastapi import Body, Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse

from app import db, ledger
from app.export import render_csv
from app.ratelimit import TenantRateLimiter
from app.auth import READER, SUPPORT, WRITER, Principal, require_role
from app.schemas import (REF_PATTERN, BulkRequest, ClientCreate, ReversalRequest, RowError,
                         parse_past_date, parse_past_month, usable_external_id, validate_row)

RefPath = Path(pattern=REF_PATTERN)


def create_app(db_path: str, principals: dict, busy_timeout_ms: int = 5000,
               rate_limit_per_minute: int | None = 600) -> FastAPI:
    """Build an app bound to one SQLite file and one trusted credential map.

    `principals` maps sha256(api_key) hex digest -> Principal. Tests pass their own
    map and a temp DB file, so every test gets an isolated app.
    `rate_limit_per_minute` is per firm (tenant); None disables it.
    """
    db.init_db(db_path)  # schema exists before any request is served
    app = FastAPI(
        title="Tenant Ledger",
        version="0.1.0",
        description=(
            "Send X-API-Key on every call except /health. Tenant and actor come from the key. "
            "Amounts are decimal strings (\"100.25\"); responses use integer *_minor fields: "
            "USD/EUR/GBP/INR have 2 decimals (100.25 -> 10025), JPY has 0."
        ),
    )
    app.state.db_path = db_path
    app.state.principals = principals
    app.state.rate_limiter = TenantRateLimiter(rate_limit_per_minute) if rate_limit_per_minute else None
    app.state.export_max_rows = 10_000  # bounds memory per CSV export

    def get_conn():
        conn = db.connect(db_path, busy_timeout_ms)
        try:
            yield conn
        finally:
            conn.close()

    @app.exception_handler(sqlite3.OperationalError)
    def sqlite_operational_error(request: Request, exc: sqlite3.OperationalError):
        # Lock timeout -> retryable 503. Anything else -> generic 500, no SQL leaked.
        if "locked" in str(exc) or "busy" in str(exc):
            return JSONResponse(
                status_code=503,
                headers={"Retry-After": "1"},
                content={"detail": "Database busy, retry the same request"},
            )
        return JSONResponse(status_code=500, content={"detail": "Internal error"})

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/clients", status_code=201)
    def register_client(
        body: ClientCreate,
        response: Response,
        principal: Principal = Depends(require_role(WRITER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        # ON CONFLICT targets only the primary key, so other constraint errors still raise.
        cur = conn.execute(
            "INSERT INTO clients (tenant_id, client_ref, created_by, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (tenant_id, client_ref) DO NOTHING",
            (principal.tenant_id, body.client_ref, principal.actor_id, db.utc_now()),
        )
        if cur.rowcount == 0:
            response.status_code = 200  # already registered in this tenant: idempotent
        return {"client_ref": body.client_ref}

    @app.get("/clients/{client_ref}")
    def get_client(
        client_ref: str = RefPath,
        principal: Principal = Depends(require_role(WRITER, READER, SUPPORT)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        row = conn.execute(
            "SELECT client_ref FROM clients WHERE tenant_id = ? AND client_ref = ?",
            (principal.tenant_id, client_ref),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Client not found")
        return {"client_ref": row["client_ref"]}

    def require_client(conn, principal: Principal, client_ref: str) -> None:
        if not ledger.client_exists(conn, principal.tenant_id, client_ref):
            raise HTTPException(status_code=404, detail="Client not found")

    @app.get("/clients/{client_ref}/balance")
    def get_balance(
        client_ref: str = RefPath,
        as_of: str | None = Query(default=None, description="YYYY-MM-DD, inclusive; default today (UTC)"),
        principal: Principal = Depends(require_role(WRITER, READER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """Effective-date view using every event recorded so far (late entries included)."""
        today = datetime.now(timezone.utc).date()
        try:
            as_of_date = parse_past_date(as_of, today) if as_of is not None else today
        except RowError as err:
            raise HTTPException(status_code=422, detail=err.message) from None
        require_client(conn, principal, client_ref)
        return {
            "client_ref": client_ref,
            "as_of": as_of_date.isoformat(),
            "balances": ledger.balances(conn, principal.tenant_id, client_ref, as_of_date.isoformat()),
        }

    @app.get("/clients/{client_ref}/transactions")
    def get_history(
        client_ref: str = RefPath,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        principal: Principal = Depends(require_role(WRITER, READER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """Newest effective date first. delta_minor is the signed effect on this client.
        Offset paging is simple, not a stable snapshot across concurrent writes."""
        require_client(conn, principal, client_ref)
        items = ledger.history(conn, principal.tenant_id, client_ref, limit, offset)
        return {"client_ref": client_ref, "limit": limit, "offset": offset, "items": items}

    @app.get("/clients/{client_ref}/summary")
    def get_monthly_summary(
        client_ref: str = RefPath,
        month: str = Query(description="YYYY-MM; current month allowed (partial), future rejected"),
        principal: Principal = Depends(require_role(WRITER, READER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """Per-currency inflow/outflow/fee/net change by effective date, adjusted for reversals."""
        try:
            first_day, last_day = parse_past_month(month, datetime.now(timezone.utc).date())
        except RowError as err:
            raise HTTPException(status_code=422, detail=err.message) from None
        require_client(conn, principal, client_ref)
        summary = ledger.monthly_summary(conn, principal.tenant_id, client_ref,
                                         first_day.isoformat(), last_day.isoformat())
        return {"client_ref": client_ref, "month": month, "summary": summary}

    @app.get("/clients/{client_ref}/export", response_class=Response,
             responses={200: {"content": {"text/csv": {}}}})
    def export_csv(
        client_ref: str = RefPath,
        from_date: str | None = Query(default=None, description="YYYY-MM-DD inclusive; default: all history"),
        to_date: str | None = Query(default=None, description="YYYY-MM-DD inclusive; default: today (UTC)"),
        principal: Principal = Depends(require_role(WRITER, READER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """CSV of the client's signed postings, oldest first. Capped; narrow the dates if too large."""
        today = datetime.now(timezone.utc).date()
        try:
            start = parse_past_date(from_date, today).isoformat() if from_date else ledger.MIN_DATE
            end = parse_past_date(to_date, today).isoformat() if to_date else today.isoformat()
        except RowError as err:
            raise HTTPException(status_code=422, detail=err.message) from None
        if start > end:
            raise HTTPException(status_code=422, detail="from_date must not be after to_date")
        require_client(conn, principal, client_ref)
        max_rows = app.state.export_max_rows
        rows = ledger.export_rows(conn, principal.tenant_id, client_ref, start, end, max_rows)
        if len(rows) > max_rows:
            raise HTTPException(status_code=422, detail=f"More than {max_rows} rows; narrow the date range")
        return Response(
            content=render_csv(rows),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{client_ref}-transactions.csv"'},
        )

    @app.get("/flags/large-amounts")
    def get_large_amount_flags(
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        principal: Principal = Depends(require_role(WRITER, READER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """Review queue of unusually large events in your firm. Flags do not block recording."""
        thresholds = [{"currency": c, "threshold_minor": t} for c, t in sorted(ledger.LARGE_AMOUNT_MINOR.items())]
        items = ledger.large_amount_events(conn, principal.tenant_id, limit, offset)
        return {"thresholds": thresholds, "limit": limit, "offset": offset, "items": items}

    @app.post("/transactions/bulk")
    def bulk_ingest(
        body: BulkRequest = Body(openapi_examples=BULK_EXAMPLE),
        principal: Principal = Depends(require_role(WRITER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """Row-level results in input order. Each valid row commits on its own, so a
        failed response may follow partial commits: retrying the same batch is safe."""
        today = datetime.now(timezone.utc).date()
        results = []
        for index, raw in enumerate(body.transactions):
            try:
                row = validate_row(raw, today)  # validated before taking the write lock
            except RowError as err:
                result = {"status": "rejected", "code": err.code, "message": err.message}
                result["external_id"] = usable_external_id(raw)
            else:
                result = {"external_id": row["external_id"], **ledger.record_event(conn, principal, row)}
                if result["status"] in ("created", "duplicate"):
                    result["flags"] = ledger.flags_for(row["amount_minor"], row["currency"])
            results.append({"index": index, **result})

        counts = Counter(r["status"] for r in results)
        return {
            "total": len(results),
            "created": counts["created"],
            "duplicates": counts["duplicate"],
            "rejected": counts["rejected"],
            "conflicts": counts["conflict"],
            "results": results,
        }

    @app.post("/transactions/{event_id}/reverse", status_code=201)
    def reverse(
        response: Response,
        event_id: str = Path(max_length=64),
        body: ReversalRequest = Body(openapi_examples=REVERSAL_EXAMPLE),
        principal: Principal = Depends(require_role(WRITER)),
        conn: sqlite3.Connection = Depends(get_conn),
    ):
        """Append-only correction: 201 created, 200 identical retry, 404 unknown, 409 conflict.
        To fix a wrong entry: reverse it, then submit a new event with a new external_id."""
        try:
            effective = parse_past_date(body.effective_date, datetime.now(timezone.utc).date())
            result = ledger.reverse_event(conn, principal, event_id, body.external_id,
                                          effective.isoformat(), body.reason)
        except RowError as err:
            raise HTTPException(status_code=422, detail=err.message) from None
        except ledger.LedgerError as err:
            raise HTTPException(status_code=err.status_code, detail=err.message) from None
        if result["status"] == "duplicate":
            response.status_code = 200
        return result

    return app


REVERSAL_EXAMPLE = {
    "reverse": {
        "summary": "Reverse an event",
        "value": {"external_id": "REV-001", "effective_date": "2026-01-12",
                  "reason": "Custodian reported incorrect amount"},
    }
}

BULK_EXAMPLE = {
    "mixed": {
        "summary": "Valid deposit, bad fee, transfer",
        "value": {"transactions": [
            {"external_id": "T-001", "client_ref": "C-001", "kind": "deposit",
             "amount": "100.25", "currency": "USD", "effective_date": "2026-01-10"},
            {"external_id": "T-002", "client_ref": "C-001", "kind": "fee",
             "amount": "-1.00", "currency": "USD", "effective_date": "2026-01-10"},
            {"external_id": "T-003", "client_ref": "C-001", "destination_client_ref": "C-002",
             "kind": "transfer", "amount": "20.00", "currency": "USD", "effective_date": "2026-01-11"},
        ]},
    }
}
