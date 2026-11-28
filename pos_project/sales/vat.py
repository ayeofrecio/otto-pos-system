"""VAT rules, shared by payment, receipts and reports."""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

DEFAULT_RATE = Decimal("0.12")
CENTAVO = Decimal("0.01")

VAT_EXEMPT = "E"
ZERO_RATED = "Z"          # any other tax code is VATable


@dataclass(frozen=True)
class VatBreakdown:
    """The four parts add up to the amount the customer pays."""
    vatable: Decimal      # net of VAT
    vat: Decimal
    exempt: Decimal
    zero_rated: Decimal


def vat_fraction(rate) -> Decimal:
    """Terminal setup may hold 12 or 0.12; both mean 12%."""
    rate = Decimal(str(rate or 0))
    if rate <= 0:
        return DEFAULT_RATE
    return rate / 100 if rate >= 1 else rate


def _round(amount) -> Decimal:
    return amount.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def vat_breakdown(lines, transaction_discount, rate) -> VatBreakdown:
    """
    lines: (tax code, line amount) pairs. Amounts include VAT, are net of item
    discounts, and are negative for returns.

    The subtotal discount is shared across the tax groups in proportion, so VAT
    is taken only from what the customer actually pays.
    """
    subtotal = exempt = zero_rated = Decimal(0)
    for tax_code, amount in lines:
        subtotal += amount
        if tax_code == VAT_EXEMPT:
            exempt += amount
        elif tax_code == ZERO_RATED:
            zero_rated += amount

    total = subtotal - transaction_discount
    kept = total / subtotal if subtotal else Decimal(1)   # share left after discount
    exempt = _round(exempt * kept)
    zero_rated = _round(zero_rated * kept)
    with_vat = total - exempt - zero_rated
    vatable = _round(with_vat / (1 + vat_fraction(rate)))
    return VatBreakdown(vatable, with_vat - vatable, exempt, zero_rated)
