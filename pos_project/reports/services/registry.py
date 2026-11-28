"""
Every report on the Reports page. To add one: write build_<name>(filters) in
bir_reports.py and add one line here; screen, PDF, CSV and audit come for free.
"""
from dataclasses import dataclass
from typing import Callable

from . import bir_reports


@dataclass(frozen=True)
class ReportDef:
    slug: str
    code: str
    title: str
    bir_ref: str
    description: str
    build: Callable
    monthly: bool = False          # widens the dates to whole months


REPORTS = {
    definition.slug: definition
    for definition in (
        ReportDef("sales-summary", "R1", "BIR Sales Summary", "2.1–2.5",
                  "One line per day and terminal: SI range, grand totals, VAT breakdown.",
                  bir_reports.build_sales_summary),
        ReportDef("void", "R2", "Void Report", "1.6, 2.6",
                  "Item voids, voided transactions and voided previous receipts.",
                  bir_reports.build_void),
        ReportDef("return", "R3", "Return / Refund Report", "1.6, 2.4",
                  "Returned items and size exchanges with their original receipt.",
                  bir_reports.build_return),
        ReportDef("discount", "R4", "Discount Report", "2.4",
                  "Item and subtotal discounts, with totals by type.",
                  bir_reports.build_discount),
        ReportDef("ejournal", "R7", "Transaction Listing / E-Journal", "3.6",
                  "Every transaction and line item, voids included.",
                  bir_reports.build_ejournal),
        ReportDef("esales", "R8", "Monthly eSales", "4.x",
                  "Monthly totals per terminal for eSales filing.",
                  bir_reports.build_esales, monthly=True),
    )
}
