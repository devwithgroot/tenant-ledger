"""Request validation. Strict types, unknown fields rejected."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

REF_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"
Ref = Annotated[str, StringConstraints(pattern=REF_PATTERN)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ClientCreate(StrictModel):
    client_ref: Ref
