"""
One report = columns + rows + totals. The screen, PDF and CSV all render this
same object, so the three can never disagree.
"""
import datetime
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

TEXT, MONEY, COUNT, DATE = "text", "money", "count", "date"
NUMERIC = (MONEY, COUNT)
BLANK = "—"                       # a value the POS does not capture
CENTAVO = Decimal("0.01")


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    kind: str = TEXT


@dataclass
class Report:
    columns: list
    rows: list                                    # dicts keyed by column key
    totals: dict = field(default_factory=dict)    # same keys; may be partial
    summary: list = field(default_factory=list)   # (label, amount) pairs
    notes: list = field(default_factory=list)


def to_money(value) -> Decimal:
    return Decimal(value or 0).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def sum_columns(columns, rows, skip=()) -> dict:
    """Totals row: every numeric column except those in `skip`."""
    if not rows:
        return {}
    return {
        column.key: sum((row.get(column.key) or 0 for row in rows), Decimal(0))
        for column in columns
        if column.kind in NUMERIC and column.key not in skip
    }


def format_value(value, kind=TEXT, grouped=True) -> str:
    """Display text for one cell. `grouped=False` omits commas (for CSV)."""
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        return value
    comma = "," if grouped else ""
    if kind == MONEY:
        return format(to_money(value), f"{comma}.2f")
    if kind == COUNT:
        number = Decimal(value)
        if number == number.to_integral_value():
            return format(int(number), f"{comma}d")
        return format(number.normalize(), "f")
    if kind == DATE and isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d")
    return str(value)


def row_texts(report, row, grouped=True) -> list:
    """The cells of one row, in column order."""
    return [format_value(row.get(c.key), c.kind, grouped) for c in report.columns]


def total_texts(report, grouped=True) -> list:
    """The totals row, labelled in its first empty cell. Empty list if none."""
    if not report.totals:
        return []
    cells = row_texts(report, report.totals, grouped)
    if not cells[0]:
        cells[0] = "TOTAL"
    return cells
