"""Production entry point. Settings come from environment variables, never from source.

LEDGER_DB_PATH     path to the SQLite file
LEDGER_PRINCIPALS  JSON: {"<sha256 hex of an API key>": {"tenant_id": "...", "actor_id": "...", "role": "writer|reader|support"}}
LEDGER_RATE_LIMIT_PER_MINUTE  optional, requests per firm per minute (default 600)

Only key digests are configured, so raw API keys are never stored in env, source or git.
Digest of a key: python -c "import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" <key>
Run: uvicorn --factory app.config:create_app_from_env --host 127.0.0.1 --port 8000
Invalid or missing config fails at startup (fail closed) rather than serving with no auth.
"""
import json
import os
import re

from fastapi import FastAPI

from app.auth import READER, SUPPORT, WRITER, Principal
from app.main import create_app

DIGEST_RE = re.compile(r"[0-9a-f]{64}")
PRINCIPAL_FIELDS = {"tenant_id", "actor_id", "role"}


class ConfigError(Exception):
    pass


def load_principals(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ConfigError("LEDGER_PRINCIPALS is not valid JSON") from None
    if not isinstance(data, dict) or not data:
        raise ConfigError("LEDGER_PRINCIPALS must be a non-empty JSON object")
    principals = {}
    for digest, entry in data.items():
        if not DIGEST_RE.fullmatch(digest):
            raise ConfigError("Each key must be a lowercase sha256 hex digest")
        if not isinstance(entry, dict) or set(entry) != PRINCIPAL_FIELDS:
            raise ConfigError("Each principal needs exactly tenant_id, actor_id and role")
        if not all(isinstance(v, str) and v.strip() for v in entry.values()):
            raise ConfigError("Principal fields must be non-empty strings")
        if entry["role"] not in (WRITER, READER, SUPPORT):
            raise ConfigError("role must be writer, reader or support")
        principals[digest] = Principal(**entry)
    return principals


def create_app_from_env(environ=None) -> FastAPI:
    environ = os.environ if environ is None else environ
    db_path = environ.get("LEDGER_DB_PATH")
    raw = environ.get("LEDGER_PRINCIPALS")
    if not db_path or not raw:
        raise ConfigError("LEDGER_DB_PATH and LEDGER_PRINCIPALS are required")
    rate = environ.get("LEDGER_RATE_LIMIT_PER_MINUTE", "600")
    if not re.fullmatch(r"[1-9][0-9]{0,6}", rate):
        raise ConfigError("LEDGER_RATE_LIMIT_PER_MINUTE must be a positive integer")
    return create_app(db_path, load_principals(raw), rate_limit_per_minute=int(rate))
