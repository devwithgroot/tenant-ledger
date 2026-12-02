"""Request validation. Strict types, unknown fields rejected, money parsed exactly."""
import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

REF_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"
Ref = Annotated[str, StringConstraints(pattern=REF_PATTERN)]

# Decimal places per currency. Money is stored as integer minor units: 100.25 USD -> 10025.
CURRENCY_EXPONENTS = {"USD": 2, "EUR": 2, "GBP": 2, "INR": 2, "JPY": 0}
MAX_MINOR = 1_000_000_000_000
AMOUNT_RE = re.compile(r"(0|[1-9][0-9]{0,12})(?:\.([0-9]+))?")  # no sign, exponent, spaces
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ClientCreate(StrictModel):
    client_ref: Ref


class BulkRequest(StrictModel):
    # list[Any] on purpose: each row is validated on its own, so one bad row
    # cannot make FastAPI reject the whole batch.
    transactions: list[Any] = Field(min_length=1, max_length=200)


class TransactionInput(StrictModel):
    external_id: Ref
    client_ref: Ref
    destination_client_ref: Ref | None = None
    kind: Literal["deposit", "withdrawal", "fee", "transfer"]
    amount: str
    currency: str
    effective_date: str


class ReversalRequest(StrictModel):
    """Only these fields. Amount, kind, clients and actor always come from the original/server."""
    external_id: Ref
    effective_date: str
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RowError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def to_minor_units(amount: str, currency: str) -> int:
    """Exact string -> integer conversion. No floats, no rounding."""
    if amount.startswith("-"):
        raise RowError("invalid_amount", "Amount must be positive")
    match = AMOUNT_RE.fullmatch(amount)
    if not match:
        raise RowError("invalid_amount", "Amount must be a decimal string like '100.25'")
    whole, fraction = match.group(1), match.group(2) or ""
    exponent = CURRENCY_EXPONENTS[currency]
    if len(fraction) > exponent:
        raise RowError("invalid_amount", f"{currency} allows at most {exponent} decimal places")
    minor = int(whole) * 10**exponent + int(fraction.ljust(exponent, "0") or "0")
    if minor <= 0:
        raise RowError("invalid_amount", "Amount must be positive")
    if minor > MAX_MINOR:
        raise RowError("invalid_amount", "Amount exceeds the maximum per event")
    return minor


def parse_past_date(value: str, today: date) -> date:
    if not DATE_RE.fullmatch(value):
        raise RowError("invalid_date", "Date must be YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise RowError("invalid_date", "Not a real calendar date") from None
    if parsed > today:
        raise RowError("invalid_date", "Date cannot be in the future")
    return parsed


MONTH_RE = re.compile(r"([0-9]{4})-([0-9]{2})")


def parse_past_month(value: str, today: date) -> tuple[date, date]:
    """'2026-01' -> (2026-01-01, 2026-01-31). Rejects bad format, month 13, future months."""
    match = MONTH_RE.fullmatch(value)
    if not match or not 1 <= int(match.group(2)) <= 12 or int(match.group(1)) < 1:
        raise RowError("invalid_month", "Month must be YYYY-MM")
    year, month = int(match.group(1)), int(match.group(2))
    first_day = date(year, month, 1)
    if first_day > today.replace(day=1):
        raise RowError("invalid_month", "Month cannot be in the future")
    next_first = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return first_day, date.fromordinal(next_first.toordinal() - 1)


# Which error code a structural (Pydantic) failure on a given field maps to.
FIELD_CODES = {"amount": "invalid_amount", "currency": "invalid_currency", "effective_date": "invalid_date"}


def validate_row(raw: Any, today: date) -> dict:
    """Return a canonical row dict or raise RowError. Never echoes raw input back."""
    try:
        row = TransactionInput.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        field = str(first["loc"][0]) if first["loc"] else ""
        raise RowError(FIELD_CODES.get(field, "invalid_row"), f"{field or 'row'}: {first['msg']}") from None

    if row.currency not in CURRENCY_EXPONENTS:
        raise RowError("invalid_currency", "Unsupported currency")
    amount_minor = to_minor_units(row.amount, row.currency)
    effective = parse_past_date(row.effective_date, today)

    if row.kind == "transfer":
        if row.destination_client_ref is None or row.destination_client_ref == row.client_ref:
            raise RowError("invalid_transfer", "Transfer needs a different destination_client_ref")
    elif row.destination_client_ref is not None:
        raise RowError("invalid_transfer", "Only transfers may have destination_client_ref")

    return {
        "external_id": row.external_id,
        "client_ref": row.client_ref,
        "destination_client_ref": row.destination_client_ref,
        "kind": row.kind,
        "amount_minor": amount_minor,
        "currency": row.currency,
        "effective_date": effective.isoformat(),
    }


def usable_external_id(raw: Any) -> str | None:
    """For rejected rows: report external_id only if it is a well-formed reference."""
    if isinstance(raw, dict):
        value = raw.get("external_id")
        if isinstance(value, str) and re.fullmatch(REF_PATTERN, value):
            return value
    return None
