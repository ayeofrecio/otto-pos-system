"""
Shared by every report: filters, the terminal's printed identity and approvals.
What each saved transaction is comes from sales/figures.py, which the X and Z
readings use too.

Reports are read-only. Nothing here writes to the database.
"""
import datetime
from dataclasses import dataclass, replace

from django.contrib.auth import get_user_model

from auditlog.models import AuditLog
from sales.figures import (  # noqa: F401  (re-exported for the reports)
    KIND_LABELS,
    NUMBERED_KINDS,
    SALE,
    VOID_ITEM,
    VOID_KINDS,
    VOID_PREVIOUS,
    VOID_TRANS,
    classify,
    is_return_line,
    sale_figures,
    summarize,
    void_amount,
)
from sales.models import TerminalConfiguration, TerminalReceiptHeader, TransactionHeader

from .table import BLANK


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Filters:
    store_id: str
    terminal_id: str          # "" means every terminal
    date_from: datetime.date
    date_to: datetime.date

    def whole_months(self):
        """The same filters, widened to complete calendar months."""
        next_month = self.date_to.replace(day=28) + datetime.timedelta(days=4)
        return replace(
            self,
            date_from=self.date_from.replace(day=1),
            date_to=next_month - datetime.timedelta(days=next_month.day),
        )


def parse_filters(data, *, store_id, terminal_id, today):
    """
    Read ?date_from&date_to&terminal. Returns (filters, error message).
    Missing dates mean today; a missing terminal means this terminal.
    """
    terminal = data.get("terminal")
    terminal = terminal_id if terminal is None else terminal.strip()
    fallback = Filters(store_id, terminal, today, today)

    dates = {}
    for name in ("date_from", "date_to"):
        text = (data.get(name) or "").strip()
        try:
            dates[name] = datetime.date.fromisoformat(text) if text else today
        except ValueError:
            return fallback, f"'{text}' is not a valid date. Use YYYY-MM-DD."

    if dates["date_to"] < dates["date_from"]:
        return fallback, "'Date to' cannot be earlier than 'Date from'."
    return Filters(store_id, terminal, **dates), ""


def date_presets(today):
    """(label, date_from, date_to) shortcuts for the filter bar."""
    yesterday = today - datetime.timedelta(days=1)
    month_start = today.replace(day=1)
    last_month_end = month_start - datetime.timedelta(days=1)
    return [
        ("Today", today, today),
        ("Yesterday", yesterday, yesterday),
        ("This month", month_start, today),
        ("Last month", last_month_end.replace(day=1), last_month_end),
    ]


def for_terminal(queryset, filters):
    """Limit a queryset that has store_id / terminal_id fields."""
    queryset = queryset.filter(store_id=filters.store_id)
    if filters.terminal_id:
        queryset = queryset.filter(terminal_id=filters.terminal_id)
    return queryset


def terminal_identity(store_id, terminal_id) -> dict:
    """Store header lines (name, TIN, address…) and branch printed on reports."""
    config = TerminalConfiguration.objects.filter(
        store_id=store_id, terminal_id=terminal_id
    ).first()
    header_lines = list(
        TerminalReceiptHeader.objects.filter(terminal=config)
        .order_by("line_number")
        .values_list("header_text", flat=True)
    ) if config else []
    return {
        "header_lines": header_lines,
        "branch": (config.branch_name if config else "") or BLANK,
    }


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------

def load_documents(filters) -> list:
    """
    Every saved transaction in the range, oldest first, by the session's business
    date (the date its Z-Reading closes). See figures.classify() for the extra
    attributes; each also gets `.business_date`.
    """
    documents = classify(
        for_terminal(TransactionHeader.objects, filters).filter(
            session__business_date__range=(filters.date_from, filters.date_to)
        ).select_related("session").order_by(
            "session__business_date", "terminal_id", "transaction_no", "id"
        )
    )
    for doc in documents:
        doc.business_date = doc.session.business_date
    return documents


# ---------------------------------------------------------------------------
# Names and approvals
# ---------------------------------------------------------------------------

def audit_entries(documents, *actions) -> dict:
    """{(action, SI number): [AuditLog rows, oldest first]} for these documents."""
    rows = AuditLog.objects.filter(
        action__in=[str(a) for a in actions],
        transaction_no__in={d.transaction_no for d in documents},
        success=True,
    ).order_by("created_at", "id")
    found = {}
    for row in rows:
        found.setdefault((row.action, row.transaction_no), []).append(row)
    return found


def approver_of(entries, action, doc) -> str:
    rows = entries.get((str(action), doc.transaction_no), [])
    names = dict.fromkeys(r.approver_username for r in rows if r.approver_username)
    return ", ".join(names) or BLANK


def user_names(user_ids) -> dict:
    """Some columns store a numeric user id; map those to usernames."""
    numeric = [int(u) for u in user_ids if str(u).isdigit()]
    users = get_user_model().objects.filter(pk__in=numeric)
    return {str(u.pk): u.get_username() for u in users}
