"""
What each saved transaction is, and what it all adds up to.

The X-Reading, Z-Reading, grand total, close-session screen and BIR reports all
use this module, so their figures cannot drift apart. Nothing here writes to
the database.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from sales.models import CashInOut, Payment, TransactionHeader
from sales.pos_constants import (
    TAG_ITEM_RETURN,
    TRTYPE_VOID_ITEM,
    TRTYPE_VOID_ITEM_LEGACY,
    TRTYPE_VOID_PREVIOUS,
    TRTYPE_VOID_TRANS,
    TRTYPE_VOID_TRANS_LEGACY,
)

SALE = "SALE"
VOID_ITEM = "VOID_ITEM"
VOID_TRANS = "VOID_TRANS"
VOID_PREVIOUS = "VOID_PREV"

VOID_KINDS = (VOID_ITEM, VOID_TRANS, VOID_PREVIOUS)
NUMBERED_KINDS = (SALE, VOID_TRANS, VOID_PREVIOUS)   # documents that use up an SI number

KIND_LABELS = {
    SALE: "Sale",
    VOID_ITEM: "Void item",
    VOID_TRANS: "Void transaction",
    VOID_PREVIOUS: "Void previous",
}

CASH_WITHDRAWAL_PCODE = "CW"     # older data stored withdrawals as payments


# ---------------------------------------------------------------------------
# One transaction
# ---------------------------------------------------------------------------

def document_kind(header, has_payments: bool) -> str:
    """
    Type "V" is used twice by the POS: F8 item void (never has payments) and
    F6 void previous, which stamps the original paid sale.
    """
    trtype = header.transaction_type
    if trtype == TRTYPE_VOID_TRANS:
        return VOID_TRANS
    if trtype == TRTYPE_VOID_PREVIOUS:
        return VOID_PREVIOUS
    if trtype in (TRTYPE_VOID_ITEM, TRTYPE_VOID_ITEM_LEGACY, TRTYPE_VOID_TRANS_LEGACY):
        return VOID_PREVIOUS if has_payments else VOID_ITEM
    return SALE


def classify(headers) -> list:
    """
    Load a TransactionHeader queryset. Each header gets `.kind`, `.lines`,
    `.tenders` and `.cancelled`.
    """
    documents = list(headers.prefetch_related("items", "payments"))
    # A separate "void previous" document points at the sale it cancels.
    cancelled = {
        (d.terminal_id, d.transaction_date, d.item_ref) for d in documents
        if d.transaction_type == TRTYPE_VOID_PREVIOUS and d.item_ref
    }
    for doc in documents:
        doc.lines = list(doc.items.all())
        doc.tenders = list(doc.payments.all())
        doc.kind = document_kind(doc, bool(doc.tenders))
        doc.cancelled = (
            doc.kind == SALE
            and (doc.terminal_id, doc.transaction_date, doc.transaction_no) in cancelled
        )
        if doc.cancelled:
            doc.kind = VOID_PREVIOUS
    return documents


def is_return_line(header, item) -> bool:
    """Covers full returns and exchanges (where only the line is tagged)."""
    return TAG_ITEM_RETURN in (item.tag1, header.return_code)


def sale_figures(doc) -> dict:
    """
    Money breakdown of one sale. `item_discount` is stored per unit.
    gross - item_disc - trans_disc - returns equals the invoice total.
    """
    gross = item_disc = returns = Decimal(0)
    for item in doc.lines:
        if is_return_line(doc, item):
            returns += abs(item.item_price_ext)
        else:
            gross += item.item_price * item.item_qty
            item_disc += item.item_discount * item.item_qty
    return {
        "gross": gross,
        "item_disc": item_disc,
        "trans_disc": doc.trans_disc_amount,
        "returns": returns,
        "net": doc.amount_total,
    }


def void_amount(doc):
    """Value voided: the sum of the document's lines."""
    return sum((abs(item.item_price_ext) for item in doc.lines), Decimal(0))


# ---------------------------------------------------------------------------
# Many transactions
# ---------------------------------------------------------------------------

@dataclass
class Tally:
    amount: Decimal = Decimal(0)
    count: int = 0

    def add(self, amount, count=1):
        self.amount += amount
        self.count += count


@dataclass
class Totals:
    beg_si: str = ""
    end_si: str = ""
    # Sales. gross is before discounts and returns; voids are never part of it.
    gross: Decimal = Decimal(0)
    item_disc: Decimal = Decimal(0)
    trans_disc: Decimal = Decimal(0)
    net: Decimal = Decimal(0)
    # VAT, as saved on each invoice
    vatable: Decimal = Decimal(0)
    vat: Decimal = Decimal(0)
    exempt: Decimal = Decimal(0)
    zero: Decimal = Decimal(0)
    items_sold: Decimal = Decimal(0)
    customer_count: int = 0
    returned: Tally = field(default_factory=Tally)            # count = invoices
    trans_discounts: Tally = field(default_factory=Tally)
    item_discounts: dict = field(default_factory=lambda: defaultdict(Tally))   # by code
    voids: dict = field(default_factory=lambda: {kind: Tally() for kind in VOID_KINDS})
    tenders: dict = field(default_factory=lambda: defaultdict(Tally))  # (description, pcode)

    @property
    def returns(self):
        return self.returned.amount

    @property
    def discounts(self):
        return self.item_disc + self.trans_disc

    @property
    def void_total(self):
        return sum((tally.amount for tally in self.voids.values()), Decimal(0))


def _add_sale(totals, doc):
    figures = sale_figures(doc)
    totals.gross += figures["gross"]
    totals.item_disc += figures["item_disc"]
    totals.net += figures["net"]
    if figures["trans_disc"]:
        totals.trans_disc += figures["trans_disc"]
        totals.trans_discounts.add(figures["trans_disc"])
    totals.vatable += doc.vatable_amount
    totals.vat += doc.vat_amount
    totals.exempt += doc.vat_exempt_amount
    totals.zero += doc.zero_rated_amount
    if doc.customer_count.isdigit():
        totals.customer_count += int(doc.customer_count)

    has_return = False
    for item in doc.lines:
        if is_return_line(doc, item):
            has_return = True
            continue
        totals.items_sold += item.item_qty
        if item.item_discount:
            totals.item_discounts[item.discount_code].add(item.item_discount * item.item_qty)
    if has_return:
        totals.returned.add(figures["returns"])

    for payment in doc.tenders:
        if payment.pcode != CASH_WITHDRAWAL_PCODE:
            totals.tenders[(payment.tender_desc, payment.pcode)].add(payment.amount)


def summarize(documents) -> Totals:
    """Add up documents returned by classify()."""
    totals = Totals()
    numbers = []
    for doc in documents:
        if doc.kind in NUMBERED_KINDS:
            numbers.append(doc.transaction_no)
        if doc.kind == SALE:
            _add_sale(totals, doc)
        elif not doc.cancelled:       # a cancelled sale is counted by its void document
            totals.voids[doc.kind].add(void_amount(doc))
    totals.beg_si = min(numbers, default="")
    totals.end_si = max(numbers, default="")
    return totals


def session_totals(session) -> Totals:
    return summarize(classify(TransactionHeader.objects.filter(session=session)))


def cash_withdrawals(session) -> Tally:
    """Cash taken out of the drawer during the session."""
    tally = Tally()
    for entry in CashInOut.objects.filter(session=session, movement_type=CashInOut.TYPE_OUT):
        tally.add(entry.amount)
    for payment in Payment.objects.filter(header__session=session, pcode=CASH_WITHDRAWAL_PCODE):
        tally.add(abs(payment.amount))
    return tally
