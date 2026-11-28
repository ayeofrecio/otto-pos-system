"""
The BIR reports. Each build_*(filters) returns a Report and writes nothing.

VAT figures come from the snapshot saved on each invoice and are never
recomputed here; the Health Check (health.py) points out inconsistencies.
"""
from collections import defaultdict
from decimal import Decimal

from auditlog.constants import Action
from sales.models import AccountingSummary
from sales.templatetags.sales_tags import DISCOUNT_TYPES
from users.models import POSSession

from . import common
from .table import BLANK, COUNT, DATE, MONEY, Column, Report, sum_columns

VOID_ACTIONS = {common.VOID_TRANS: Action.VOID_TRANS, common.VOID_PREVIOUS: Action.VOID_PREVIOUS}
NO_REASON = "The POS does not record a reason yet (BIR review, control 1.6)."


# ---------------------------------------------------------------------------
# R1  BIR Sales Summary
# ---------------------------------------------------------------------------

SALES_SUMMARY_COLUMNS = [
    Column("date", "Date", DATE),
    Column("terminal", "Term."),
    Column("beg_si", "Beg. SI"),
    Column("end_si", "End SI"),
    Column("beg_gt", "Beg. Grand Total", MONEY),
    Column("end_gt", "End Grand Total", MONEY),
    Column("gross", "Gross Sales", MONEY),
    Column("vatable", "VATable (net)", MONEY),
    Column("vat", "VAT", MONEY),
    Column("exempt", "VAT Exempt", MONEY),
    Column("zero", "Zero Rated", MONEY),
    Column("item_disc", "Item Disc.", MONEY),
    Column("trans_disc", "Subtotal Disc.", MONEY),
    Column("returns", "Returns", MONEY),
    Column("voids", "Voids", MONEY),
    Column("net", "Net Sales", MONEY),
    Column("z_counter", "Z No."),
    Column("reset_counter", "Reset No."),
]

def grand_totals(filters) -> dict:
    """{(date, terminal): (old, new)} as saved when each Z-Reading closed."""
    saved = common.for_terminal(AccountingSummary.objects, filters).filter(
        transaction_date__range=(filters.date_from, filters.date_to)
    )
    totals = {}
    for row in saved:
        key = (row.transaction_date, row.terminal_id)
        old, new = totals.get(key, (row.old_total, row.new_total))
        totals[key] = (min(old, row.old_total), max(new, row.new_total))
    return totals


def closed_sessions(filters):
    return common.for_terminal(POSSession.objects, filters).filter(
        status=POSSession.STATUS_CLOSED,
        business_date__range=(filters.date_from, filters.date_to),
    ).order_by("business_date", "id")


def _z_counters(filters) -> dict:
    """{(date, terminal): number of closed sessions up to that day}."""
    closed = common.for_terminal(POSSession.objects, filters).filter(
        status=POSSession.STATUS_CLOSED, business_date__lte=filters.date_to
    ).order_by("business_date", "id")
    running = defaultdict(int)
    counters = {}
    for terminal, date in closed.values_list("terminal_id", "business_date"):
        running[terminal] += 1
        counters[(date, terminal)] = running[terminal]
    return counters


def build_sales_summary(filters) -> Report:
    days = defaultdict(list)
    for doc in common.load_documents(filters):
        days[(doc.business_date, doc.terminal_id)].append(doc)
    for session in closed_sessions(filters):          # a Z day with no sales
        days.setdefault((session.business_date, session.terminal_id), [])

    saved_totals = grand_totals(filters)
    z_counters = _z_counters(filters)
    rows = []
    for key in sorted(days):
        date, terminal = key
        totals = common.summarize(days[key])
        old, new = saved_totals.get(key, (BLANK, BLANK))
        rows.append(dict(
            date=date, terminal=terminal,
            beg_si=totals.beg_si or BLANK, end_si=totals.end_si or BLANK,
            beg_gt=old, end_gt=new,
            gross=totals.gross, vatable=totals.vatable, vat=totals.vat,
            exempt=totals.exempt, zero=totals.zero,
            item_disc=totals.item_disc, trans_disc=totals.trans_disc,
            returns=totals.returns, voids=totals.void_total, net=totals.net,
            z_counter=str(z_counters.get(key, BLANK)), reset_counter=BLANK,
        ))

    return Report(
        SALES_SUMMARY_COLUMNS, rows,
        totals=sum_columns(SALES_SUMMARY_COLUMNS, rows, skip=("beg_gt", "end_gt")),
        notes=[
            "Net sales = gross − item discounts − subtotal discounts − returns. "
            "Voids are not part of gross.",
            "Grand totals are the values saved at each Z-Reading (— means none saved). "
            "Each day adds its gross sales.",
            "Z No. is counted from closed sessions. The POS keeps no reset counter yet.",
        ],
    )


# ---------------------------------------------------------------------------
# R2  Void Report
# ---------------------------------------------------------------------------

def _items_text(lines) -> str:
    return "; ".join(
        f"{i.item_description or i.item_code} x{i.item_qty:.0f}" for i in lines
    )


def build_void(filters) -> Report:
    columns = [
        Column("date", "Date", DATE), Column("time", "Time"), Column("si", "SI No."),
        Column("type", "Void Type"), Column("items", "Items"), Column("qty", "Qty", COUNT),
        Column("amount", "Amount", MONEY), Column("cashier", "Cashier"),
        Column("approver", "Approved By"), Column("reason", "Reason"),
    ]
    voids = [d for d in common.load_documents(filters)
             if d.kind in common.VOID_KINDS and not d.cancelled]
    entries = common.audit_entries(voids, *VOID_ACTIONS.values())
    managers = common.user_names(d.user_id2 for d in voids)

    rows, by_type = [], defaultdict(Decimal)
    for doc in voids:
        action = VOID_ACTIONS.get(doc.kind)
        approver = common.approver_of(entries, action, doc) if action else BLANK
        if approver == BLANK and doc.user_id2:
            approver = managers.get(doc.user_id2, doc.user_id2)
        amount = common.void_amount(doc)
        label = common.KIND_LABELS[doc.kind]
        by_type[label] += amount
        rows.append(dict(
            date=doc.business_date, time=doc.transaction_time, si=doc.transaction_no,
            type=label, items=_items_text(doc.lines),
            qty=sum(i.item_qty for i in doc.lines), amount=amount,
            cashier=doc.user_id, approver=approver, reason=BLANK,
        ))

    return Report(
        columns, rows, totals=sum_columns(columns, rows),
        summary=sorted(by_type.items()),
        notes=[NO_REASON,
               "Item voids need no manager approval in the POS, so none is shown.",
               "For a void previous, Time is the time of the original sale."],
    )


# ---------------------------------------------------------------------------
# R3  Return / Refund / Exchange Report
# ---------------------------------------------------------------------------

def build_return(filters) -> Report:
    columns = [
        Column("date", "Date", DATE), Column("si", "SI No."), Column("type", "Type"),
        Column("original_si", "Original SI"), Column("item", "Item"), Column("size", "Size"),
        Column("qty", "Qty", COUNT), Column("amount", "Returned", MONEY),
        Column("replacement", "Replacement", MONEY),
        Column("refund", "Cash Refunded", MONEY),
        Column("cashier", "Cashier"), Column("approver", "Approved By"),
        Column("reason", "Reason"),
    ]
    returns = []
    for doc in common.load_documents(filters):
        if doc.kind != common.SALE:
            continue
        returned = [i for i in doc.lines if common.is_return_line(doc, i)]
        if returned:
            returns.append((doc, returned))

    entries = common.audit_entries([doc for doc, _ in returns], Action.RETURN_ITEM)
    rows = []
    for doc, returned in returns:
        replacement = sum(i.item_price_ext for i in doc.lines
                          if not common.is_return_line(doc, i))
        sources = dict.fromkeys(
            str(e.details.get("source_transaction") or "")
            for e in entries.get((str(Action.RETURN_ITEM), doc.transaction_no), [])
        )
        original = ", ".join(s for s in sources if s) or BLANK
        for number, item in enumerate(returned):
            first = number == 0          # invoice-level amounts appear once
            rows.append(dict(
                date=doc.business_date, si=doc.transaction_no,
                type="Exchange" if replacement else "Return",
                original_si=original, item=item.item_description or item.item_code,
                size=item.item_size, qty=item.item_qty, amount=abs(item.item_price_ext),
                replacement=replacement if first else None,
                refund=max(-doc.amount_total, Decimal(0)) if first else None,
                cashier=doc.user_id,
                approver=common.approver_of(entries, Action.RETURN_ITEM, doc),
                reason=BLANK,
            ))

    return Report(
        columns, rows, totals=sum_columns(columns, rows),
        notes=[NO_REASON, "Original SI and approver come from the audit log."],
    )


# ---------------------------------------------------------------------------
# R4  Discount Report
# ---------------------------------------------------------------------------

def _discount_label(code) -> str:
    labels = {d["code"]: d["label"] for d in DISCOUNT_TYPES}
    return f"{code} {labels[code]}" if code in labels else (code or "Unlabelled")


def _percent(part, whole) -> str:
    return f"{part / whole * 100:.0f}%" if whole else BLANK


def build_discount(filters) -> Report:
    columns = [
        Column("date", "Date", DATE), Column("si", "SI No."), Column("level", "Level"),
        Column("type", "Discount Type"), Column("item", "Item"), Column("rate", "Rate"),
        Column("base", "Base Amount", MONEY), Column("discount", "Discount", MONEY),
        Column("cashier", "Cashier"),
    ]
    rows, by_type = [], defaultdict(Decimal)

    def add(doc, level, label, item, base, discount):
        by_type[f"{level}: {label}"] += discount
        rows.append(dict(
            date=doc.business_date, si=doc.transaction_no, level=level, type=label,
            item=item, rate=_percent(discount, base), base=base, discount=discount,
            cashier=doc.user_id,
        ))

    for doc in common.load_documents(filters):
        if doc.kind != common.SALE:
            continue
        for item in doc.lines:
            if item.item_discount and not common.is_return_line(doc, item):
                add(doc, "Item", _discount_label(item.discount_code),
                    item.item_description or item.item_code,
                    item.item_price * item.item_qty, item.item_discount * item.item_qty)
        if doc.trans_disc_amount:
            add(doc, "Subtotal", doc.trans_disc_label or "Unlabelled", "",
                doc.subtotal, doc.trans_disc_amount)

    return Report(
        columns, rows, totals=sum_columns(columns, rows, skip=("base",)),
        summary=sorted(by_type.items()),
        notes=["Discounts on voided invoices and on returned lines are excluded.",
               "The POS does not record who approved a discount."],
    )


# ---------------------------------------------------------------------------
# R7  Transaction Listing / E-Journal
# ---------------------------------------------------------------------------

def build_ejournal(filters) -> Report:
    columns = [
        Column("date", "Date", DATE), Column("time", "Time"), Column("terminal", "Term."),
        Column("si", "SI No."), Column("type", "Type"), Column("cashier", "Cashier"),
        Column("code", "Item Code"), Column("item", "Description"), Column("size", "Size"),
        Column("qty", "Qty", COUNT), Column("price", "Price", MONEY),
        Column("discount", "Unit Disc.", MONEY), Column("amount", "Line Amount", MONEY),
        Column("invoice_total", "Invoice Total", MONEY),
        Column("void_total", "Voided Total", MONEY),
        Column("tender", "Tender"),
    ]
    rows = []
    for doc in common.load_documents(filters):
        sale = doc.kind == common.SALE
        tender = ", ".join(f"{p.tender_desc or p.pcode} {p.amount:,.2f}" for p in doc.tenders)
        for number, item in enumerate(doc.lines or [None]):
            first = number == 0          # invoice-level amounts appear once
            returned = bool(item) and common.is_return_line(doc, item)
            rows.append(dict(
                date=doc.business_date, time=doc.transaction_time,
                terminal=doc.terminal_id, si=doc.transaction_no,
                type=common.KIND_LABELS[doc.kind] + (" / return" if returned else ""),
                cashier=doc.user_id,
                code=item.item_code if item else "",
                item=item.item_description if item else "",
                size=item.item_size if item else "",
                qty=item.item_qty if item else None,
                price=item.item_price if item else None,
                discount=item.item_discount if item else None,
                amount=item.item_price_ext if item else None,
                invoice_total=doc.amount_total if first and sale else None,
                void_total=(common.void_amount(doc)
                            if first and not sale and not doc.cancelled else None),
                tender=tender if first else "",
            ))

    totals = sum_columns(columns, rows, skip=("qty", "price", "discount", "amount"))
    return Report(columns, rows, totals=totals,
                  notes=["Invoice Total is net of all discounts and returns."])


# ---------------------------------------------------------------------------
# R8  Monthly eSales per terminal
# ---------------------------------------------------------------------------

def build_esales(filters) -> Report:
    """Rolls up the Sales Summary, so the two always agree."""
    columns = [
        Column("month", "Month"), Column("terminal", "Term."), Column("min", "MIN"),
        Column("gross", "Gross Sales", MONEY), Column("vatable", "VATable", MONEY),
        Column("exempt", "VAT Exempt", MONEY), Column("zero", "Zero Rated", MONEY),
        Column("vat", "VAT", MONEY), Column("net", "Net Sales", MONEY),
        Column("last_si", "Last SI"),
    ]
    amounts = [c.key for c in columns if c.kind == MONEY]
    months = {}
    for day in build_sales_summary(filters.whole_months()).rows:
        key = (day["date"].strftime("%Y-%m"), day["terminal"])
        row = months.setdefault(key, {
            "month": key[0], "terminal": key[1], "min": BLANK, "last_si": BLANK,
            **dict.fromkeys(amounts, Decimal(0)),
        })
        for name in amounts:
            row[name] += day[name]
        if day["end_si"] != BLANK:
            row["last_si"] = day["end_si"]     # days arrive in date order

    rows = [months[key] for key in sorted(months)]
    return Report(
        columns, rows, totals=sum_columns(columns, rows),
        notes=["Covers whole calendar months of the chosen dates.",
               "The POS has no MIN field yet (BIR review, Phase 4)."],
    )
