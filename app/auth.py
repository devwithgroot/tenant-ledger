"""API key -> trusted principal (tenant, actor, role). Nothing else identifies a caller."""
import hashlib
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import APIKeyHeader

WRITER, READER, SUPPORT = "writer", "reader", "support"

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    actor_id: str
    role: str


def key_digest(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def require_role(*allowed_roles: str):
    """FastAPI dependency: 401 for missing/unknown key, 403 for wrong role."""

    def dependency(request: Request, api_key: str | None = Depends(api_key_header)) -> Principal:
        principal = request.app.state.principals.get(key_digest(api_key)) if api_key else None
        if principal is None:
            raise HTTPException(status_code=401, detail="Missing or invalid API key")
        if principal.role not in allowed_roles:
            raise HTTPException(status_code=403, detail="Not permitted for this role")
        return principal

    return dependency
