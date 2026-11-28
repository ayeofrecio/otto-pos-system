"""
Database side of a Z-Reading:
  • update_z_reading_db(session, user) – grand total (POSNBR) + AccountingSummary

The figures come from sales/figures.py, the same ones the Z-Reading prints.
Call it once per closed session, after the Z-Reading has been built.
"""

from datetime import datetime, timezone

from django.db import transaction

from sales import figures
from sales.models import AccountingSummary, POSTransNumber, Tender

AMOUNT_DISCOUNT_CODES = ("IA", "SA")   # fixed-amount item discounts


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _summary_fields(session) -> dict:
    """AccountingSummary values for one session (without the grand totals)."""
    totals = figures.session_totals(session)
    withdrawals = figures.cash_withdrawals(session)

    by_percent, by_amount = figures.Tally(), figures.Tally()
    for code, tally in totals.item_discounts.items():
        target = by_amount if code in AMOUNT_DISCOUNT_CODES else by_percent
        target.add(tally.amount, tally.count)

    fields = {
        "items_sold": totals.items_sold,
        "customer_count": totals.customer_count,
        # Returns
        "return_count": totals.returned.count,
        "return_total": totals.returned.amount,
        # Item discounts and subtotal discounts
        "item_disc_count": by_percent.count,
        "item_disc_total": by_percent.amount,
        "item_disc_a_count": by_amount.count,
        "item_disc_a_total": by_amount.amount,
        "trans_disc_count": totals.trans_discounts.count,
        "trans_disc_total": totals.trans_discounts.amount,
        "trans_disc_a_count": 0,
        "trans_disc_a_total": 0,
        # Cash withdrawals
        "withdrawal_count": withdrawals.count,
        "withdrawal_total": withdrawals.amount,
        # SI range
        "first_trans_no": totals.beg_si or "00000000",
        "last_trans_no": totals.end_si or "00000000",
        # Readings
        "x_reading": totals.net,
        "z_reading": totals.net,
        # VAT
        "non_vat": totals.exempt + totals.zero,
        "vatable": totals.vatable,
    }

    for prefix, kind in (("void_item", figures.VOID_ITEM),
                         ("void_prev", figures.VOID_PREVIOUS),
                         ("void_trans", figures.VOID_TRANS)):
        fields[f"{prefix}_count"] = totals.voids[kind].count
        fields[f"{prefix}_total"] = totals.voids[kind].amount

    # P01–P24 tender buckets, in tender-code order
    for number, tender in enumerate(Tender.objects.order_by("pcode")[:24], start=1):
        paid = figures.Tally()
        for (_, pcode), tally in totals.tenders.items():
            if pcode == tender.pcode:
                paid.add(tally.amount, tally.count)
        fields[f"p{number:02d}_count"] = paid.count
        fields[f"p{number:02d}_total"] = paid.amount

    return {"gross": totals.gross, "net": totals.net, "fields": fields}


@transaction.atomic
def update_z_reading_db(session, user) -> None:
    """
    Updates:
      • POSNBR – the grand total grows by this session's gross sales (before
        discounts and returns, voids excluded), so it can never go down.
        The transaction number is left alone: sales own that counter.
      • AccountingSummary – session summary (one row per user per day).

    Raises ValueError if POSNBR doesn't exist (seeding issue).
    """
    try:
        pos_nbr = POSTransNumber.objects.select_for_update().get()
    except POSTransNumber.DoesNotExist:
        raise ValueError("POSTransNumber row not found. Run the seed migration first.")

    data = _summary_fields(session)
    old_total = pos_nbr.grand_tot

    pos_nbr.grand_tot = old_total + data["gross"]   # cumulative
    pos_nbr.grand_tot2 = data["net"]                # this session's net
    pos_nbr.prev_ctr = pos_nbr.curr_ctr             # roll over
    pos_nbr.curr_ctr = 0                            # reset for next session
    pos_nbr.save(update_fields=["grand_tot", "grand_tot2", "prev_ctr", "curr_ctr"])

    fields = {**data["fields"], "new_total": pos_nbr.grand_tot}
    AccountingSummary.objects.update_or_create(
        store_id=session.store_id,
        terminal_id=session.terminal_id,
        transaction_date=session.business_date,
        user_id=str(user.id),
        defaults=fields,
        # A second session on the same day keeps the day's starting total.
        create_defaults={**fields, "old_total": old_total},
    )
