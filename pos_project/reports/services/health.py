"""
BIR Health Check: automatic cross-checks to run before filing. Read-only.
Each check lists what is wrong; an empty list means it passed.
"""
from collections import Counter
from dataclasses import dataclass

from sales.models import SuspendedTransaction
from sales.pos_constants import TRTYPE_VOID_PREVIOUS

from . import bir_reports, common, z_history
from .table import BLANK, CENTAVO

SHOWN = 15          # problems listed per check


@dataclass
class Check:
    title: str
    problems: list

    @property
    def ok(self):
        return not self.problems

    @property
    def shown(self):
        return self.problems[:SHOWN]

    @property
    def hidden_count(self):
        return max(len(self.problems) - SHOWN, 0)


def _differs(a, b):
    return abs(a - b) >= CENTAVO


def _invoice(doc):
    return f"Terminal {doc.terminal_id} SI {doc.transaction_no} ({doc.business_date})"


def check_numbering(filters, documents):
    """Invoice numbers must be unique and without gaps."""
    used = {}
    for doc in documents:
        # A separate void-previous document borrows the next sale's number.
        if doc.kind in common.NUMBERED_KINDS and doc.transaction_type != TRTYPE_VOID_PREVIOUS:
            used.setdefault(doc.terminal_id, Counter())[doc.transaction_no] += 1

    parked = set(
        common.for_terminal(SuspendedTransaction.objects, filters)
        .values_list("terminal_id", "transaction_no")
    )
    problems = []
    for terminal, counts in sorted(used.items()):
        problems += [f"Terminal {terminal}: SI {number} is used {times} times"
                     for number, times in sorted(counts.items()) if times > 1]
        numbers = sorted({int(n) for n in counts if n.isdigit()})
        for before, after in zip(numbers, numbers[1:]):
            if after - before > 1:
                first, last = f"{before + 1:08d}", f"{after - 1:08d}"
                text = first if first == last else f"{first} to {last}"
                note = " (suspended sale)" if (terminal, first) in parked else ""
                problems.append(f"Terminal {terminal}: missing SI {text}{note}")
    return Check("Invoice numbers are unique with no gaps", problems)


def check_totals(documents):
    """Lines, discounts and payments must add up to each invoice total."""
    problems = []
    for doc in documents:
        if doc.kind != common.SALE:
            continue
        figures = common.sale_figures(doc)
        from_lines = (figures["gross"] - figures["item_disc"]
                      - figures["trans_disc"] - figures["returns"])
        if _differs(from_lines, doc.amount_total):
            problems.append(f"{_invoice(doc)}: lines give {from_lines:,.2f}, "
                            f"invoice total is {doc.amount_total:,.2f}")
        paid = sum(p.amount for p in doc.tenders)
        if _differs(paid, doc.amount_total):
            problems.append(f"{_invoice(doc)}: payments {paid:,.2f}, "
                            f"invoice total {doc.amount_total:,.2f}")
    return Check("Items, discounts and payments match invoice totals", problems)


def check_vat(documents):
    """The saved VAT breakdown must add up to the invoice total."""
    problems = []
    for doc in documents:
        if doc.kind != common.SALE:
            continue
        if doc.vat_rate >= 1:
            problems.append(f"{_invoice(doc)}: VAT rate saved as {doc.vat_rate:f} "
                            "(12% should be 0.12)")
        breakdown = (doc.vatable_amount + doc.vat_amount
                     + doc.vat_exempt_amount + doc.zero_rated_amount)
        if _differs(breakdown, doc.amount_total):
            problems.append(f"{_invoice(doc)}: VAT breakdown {breakdown:,.2f}, "
                            f"invoice total {doc.amount_total:,.2f}")
    return Check("VAT breakdown matches invoice totals", problems)


def check_grand_totals(filters):
    """Each day adds its gross sales to the grand total, with no jumps."""
    problems = []
    previous = {}                           # terminal -> last saved ending total
    for day in bir_reports.build_sales_summary(filters).rows:
        label = f"Terminal {day['terminal']} {day['date']}"
        old, new = day["beg_gt"], day["end_gt"]
        if old == BLANK:
            problems.append(f"{label}: no grand total was saved (day not Z-read?)")
            continue
        if _differs(new - old, day["gross"]):
            problems.append(f"{label}: grand total grew by {new - old:,.2f}, "
                            f"gross sales are {day['gross']:,.2f}")
        last = previous.get(day["terminal"])
        if last is not None and _differs(old, last):
            problems.append(f"{label}: starts at {old:,.2f}, previous day ended at {last:,.2f}")
        previous[day["terminal"]] = new
    return Check("Grand total is continuous and matches gross sales", problems)


def check_z_files(filters):
    """Every closed session needs a saved, printed Z-Reading."""
    printed = {}
    for entry in z_history.list_entries(filters):
        printed[entry.session_id] = printed.get(entry.session_id, False) or entry.printed
    problems = []
    for session in bir_reports.closed_sessions(filters):
        label = f"Terminal {session.terminal_id} {session.business_date} session {session.pk}"
        if session.pk not in printed:
            problems.append(f"{label}: no saved Z-Reading")
        elif not printed[session.pk]:
            problems.append(f"{label}: Z-Reading was saved but never printed")
    return Check("Every closed day has a printed Z-Reading on file", problems)


def check_dates(documents):
    """An invoice's date should be the business date that its Z closes."""
    problems = [
        f"{_invoice(doc)}: dated {doc.transaction_date}"
        for doc in documents if doc.transaction_date != doc.business_date
    ]
    return Check("Invoice dates match the business date", problems)


def run_checks(filters) -> list:
    documents = common.load_documents(filters)
    return [
        check_numbering(filters, documents),
        check_totals(documents),
        check_vat(documents),
        check_grand_totals(filters),
        check_z_files(filters),
        check_dates(documents),
    ]
