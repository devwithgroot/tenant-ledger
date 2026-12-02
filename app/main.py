"""App factory and HTTP routes."""
import sqlite3

from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from fastapi.responses import JSONResponse

from app import db
from app.auth import READER, SUPPORT, WRITER, Principal, require_role
from app.schemas import REF_PATTERN, ClientCreate

RefPath = Path(pattern=REF_PATTERN)


def create_app(db_path: str, principals: dict, busy_timeout_ms: int = 5000) -> FastAPI:
    """Build an app bound to one SQLite file and one trusted credential map.

    `principals` maps sha256(api_key) hex digest -> Principal. Tests pass their own
    map and a temp DB file, so every test gets an isolated app.
    """
    db.init_db(db_path)  # schema exists before any request is served
    app = FastAPI(
        title="Tenant Ledger",
        version="0.1.0",
        description="Send X-API-Key on every call except /health. Tenant and actor come from the key.",
    )
    app.state.db_path = db_path
    app.state.principals = principals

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

    return app
