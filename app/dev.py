"""Local demo runner: `python -m app.dev`.

Uses PUBLIC demo keys on purpose, so it binds to 127.0.0.1 only. Never use these keys elsewhere.
"""
import uvicorn

from app.auth import Principal, key_digest
from app.main import create_app

DEMO_KEYS = {
    "demo-a-writer": Principal("tenant-a", "demo-a-writer", "writer"),
    "demo-a-reader": Principal("tenant-a", "demo-a-reader", "reader"),
    "demo-a-support": Principal("tenant-a", "demo-a-support", "support"),
    "demo-b-writer": Principal("tenant-b", "demo-b-writer", "writer"),
}

if __name__ == "__main__":
    app = create_app("ledger-dev.db", {key_digest(k): p for k, p in DEMO_KEYS.items()})
    uvicorn.run(app, host="127.0.0.1", port=8000)
