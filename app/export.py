"""CSV rendering for client history exports."""
import csv
import io

from app.schemas import CURRENCY_EXPONENTS

COLUMNS = ["effective_date", "recorded_at", "id", "external_id", "kind", "currency", "delta_minor", "delta",
           "client_ref", "destination_client_ref", "actor_id", "reversal_of", "reversal_reason"]
# Free-text/identifier columns get spreadsheet formula-injection protection.
TEXT_COLUMNS = {"id", "external_id", "client_ref", "destination_client_ref", "actor_id",
                "reversal_of", "reversal_reason"}
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def format_minor(minor: int, currency: str) -> str:
    """Exact integer -> decimal string: (-2000, 'USD') -> '-20.00', (1500, 'JPY') -> '1500'."""
    exponent = CURRENCY_EXPONENTS[currency]
    sign = "-" if minor < 0 else ""
    whole, fraction = divmod(abs(minor), 10**exponent)
    return f"{sign}{whole}.{fraction:0{exponent}d}" if exponent else f"{sign}{whole}"


def csv_safe(value):
    """A cell starting with = + - @ could run as a formula in Excel/Sheets; prefix it with '."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def render_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for row in rows:
        row = {**row, "delta": format_minor(row["delta_minor"], row["currency"])}
        writer.writerow([csv_safe(row[c]) if c in TEXT_COLUMNS else row[c] for c in COLUMNS])
    return buffer.getvalue()
