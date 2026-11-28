"""
Layout of the X-Reading and Z-Reading printouts. The figures come from
sales/figures.py; this module only formats them as printer bytes.
"""
import datetime
from decimal import Decimal

from . import archive, figures

X_READING = "X"
Z_READING = "Z"

_CENTER = b"\x1b\x61\x01"
_LEFT = b"\x1b\x61\x00"
_CUT = b"\x1d\x56\x00"

AMOUNT_DISCOUNT_CODES = ("IA", "SA")   # fixed-amount item discounts
SENIOR_CODE = "SC"


def _discount_rows(totals):
    """(label, Tally): every discount lands in exactly one row."""
    rows = {label: figures.Tally() for label in (
        "Item Disc.", "Item Amt Disc.", "Senior % Disc.", "     Amt.Disc.")}
    labels = {"IA": "Item Amt Disc.", SENIOR_CODE: "Senior % Disc.", "SA": "     Amt.Disc."}
    for code, tally in totals.item_discounts.items():
        rows[labels.get(code, "Item Disc.")].add(tally.amount, tally.count)
    return [*rows.items(), ("Subtotal Disc.", totals.trans_discounts)]


class _Page:
    """Collects the lines of one printout."""

    def __init__(self, width):
        self.width = width
        self.printer = archive.BufferPrinter()

    def command(self, data: bytes):
        self.printer.write(data)

    def line(self, text=""):
        self.printer.write((str(text) + "\n").encode("utf-8"))

    def separator(self, char="-"):
        self.line(char * self.width)

    def amount(self, label, amount):
        self.line(f"{label:<{self.width - 16}}{amount:>10,.2f}")

    def tally(self, label, tally):
        """Indented row with amount and count."""
        self.line(f"     {label:<{self.width - 21}}{tally.amount:>10,.2f}{tally.count:>5}")

    def tender(self, label, tally):
        self.line(f"{label:<{self.width - 25}}{tally.amount:>18,.2f}{tally.count:>6}")

    def summary(self, label, amount):
        self.line(f"{label:<{self.width - 13}}{amount:>10,.2f}")

    def count(self, label, value, indent=15):
        self.line(f"{label:<{self.width - 16}}{int(value):>{indent}}")


def render(kind, session, operator, *, totals, withdrawals, old_grand_total,
           header_lines, footers, width) -> bytes:
    """
    The new grand total is the old one plus this session's gross sales, which
    is what update_z_reading_db() saves.
    """
    is_z = kind == Z_READING
    page = _Page(width)

    page.command(_CENTER)
    for text in header_lines:
        page.line(text)
    page.line(f"\n***** {kind}-Reading Report *****\n".center(width))
    page.command(_LEFT)

    page.line(f"StoreId    : {session.store_id}")
    page.line(f"Terminal No: {session.terminal_id}")
    page.line(f"User Id    : {operator}")
    page.line(f"Date       : {session.business_date:%m/%d/%Y}")
    if not is_z:
        page.line(f"Time       : {datetime.datetime.now():%I:%M:%S %p}")
    page.line(f"\nBEG. SI    : {totals.beg_si or '00000000'}")
    page.line(f"END. SI    : {totals.end_si or '00000000'}\n")

    negatives = [
        ("Void Line Item", totals.voids[figures.VOID_ITEM]),
        ("Void Transaction", totals.voids[figures.VOID_TRANS]),
        ("Void Previous", totals.voids[figures.VOID_PREVIOUS]),
        ("Item Returns", totals.returned),
        ("Cash Withdrawal", withdrawals),
    ]
    negative_total = sum((tally.amount for _, tally in negatives), Decimal(0))
    page.line("Negative Entries")
    for label, tally in negatives:
        page.tally(label, tally)
    page.separator()
    page.amount("Total", negative_total)
    page.line()

    page.amount("GROSS SALES", totals.gross)
    page.line("\nLess:Discounts")
    for label, tally in _discount_rows(totals):
        page.tally(label, tally)
    page.separator()
    page.amount("Total", totals.discounts)
    page.amount("Less:Returns", totals.returns)

    page.line()
    page.count("Customer Count", totals.customer_count)
    page.count("Total Item Sold", totals.items_sold)
    page.separator()

    for (description, pcode), tally in sorted(totals.tenders.items()):
        page.tender((description or pcode or "CASH").upper(), tally)
    page.separator()
    page.amount("NET SALES", totals.net)
    page.separator()

    if is_z:
        page.line("Terminal Summary Total".center(width))
        page.separator("=")
        page.summary("OLD GRAND TOTAL", old_grand_total)
        page.summary("NEW GRAND TOTAL", old_grand_total + totals.gross)
        page.separator()
        page.count("Total Customer Count", totals.customer_count, indent=13)
        page.count("Total Item Sold", totals.items_sold, indent=13)
        page.summary("Total Neg. Entries", negative_total)
        page.summary("Total Gross Sales", totals.gross)
        page.summary("Total Discounts", totals.discounts)
        page.summary("Total Returns", totals.returns)
        page.summary("Less Withdrawals:", withdrawals.amount)
        page.summary("Total Daily Sales", totals.net)
        page.separator("=")

    page.summary("VAT-Exempt:", totals.exempt)
    page.summary("Zero-Rated:", totals.zero)
    page.summary("Vatable:", totals.vatable)
    page.summary("VAT Amount:", totals.vat)
    page.separator("=")

    page.command(_CENTER)
    for footer in footers:
        page.command(_CENTER if footer.is_centered else _LEFT)
        page.line(footer.footer_text)
    if not footers:
        page.line("Thank you!" if is_z else "** THIS IS NOT AN OFFICIAL RECEIPT **")
    page.command(_LEFT)
    page.line("\n\n\n\n\n")
    page.command(_CUT)
    return page.printer.data
