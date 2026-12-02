"""App factory and HTTP routes."""
from fastapi import FastAPI


def create_app(db_path: str, principals: dict) -> FastAPI:
    """Build an app bound to one SQLite file and one trusted credential map.

    `principals` maps sha256(api_key) hex digest -> Principal. Tests pass their own
    map and a temp DB file, so every test gets an isolated app.
    """
    app = FastAPI(title="Tenant Ledger", version="0.1.0")
    app.state.db_path = db_path
    app.state.principals = principals

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app
