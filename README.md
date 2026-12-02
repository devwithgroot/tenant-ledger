# Tenant Ledger (Python 3.11+, FastAPI, SQLite)
Install: `python -m pip install -r requirements.txt` (prefer a virtual environment).
Run local demo: `python -m app.dev` (creates `ledger-dev.db`, binds to 127.0.0.1:8000).
Open http://127.0.0.1:8000/docs, Authorize with X-API-Key `demo-a-writer`, `demo-a-reader`, `demo-a-support` or `demo-b-writer` (public, local only); register clients before ingesting.
Tests: `python -m pytest -q`
