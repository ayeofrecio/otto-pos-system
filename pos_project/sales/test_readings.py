"""Tests for VAT (sales/vat.py), X/Z readings and the grand total."""
import re
from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse

from reports.tests import DAY1, _ReportData
from sales.helper import update_z_reading_db
from sales.models import (
    AccountingSummary,
    Item,
    POSTransNumber,
    TransactionHeader,
)
from sales.vat import vat_breakdown, vat_fraction


def money(text):
    return Decimal(text)


class VatTests(SimpleTestCase):
    def breakdown(self, lines, discount="0", rate="0.12"):
        result = vat_breakdown(
            [(code, money(amount)) for code, amount in lines], money(discount), money(rate))
        return (result.vatable, result.vat, result.exempt, result.zero_rated)

    def assertParts(self, actual, *expected):
        self.assertEqual(actual, tuple(money(value) for value in expected))

    def test_rate_may_be_saved_as_percent_or_fraction(self):
        for saved in ("12", "12.0000", "0.12", None, "0"):
            self.assertEqual(vat_fraction(saved), money("0.12"), saved)

    def test_vat_is_inside_the_price(self):
        self.assertParts(self.breakdown([("V", "1120")], rate="12"), "1000", "120", "0", "0")

    def test_subtotal_discount_comes_off_before_vat(self):
        self.assertParts(self.breakdown([("V", "1120")], discount="112"),
                         "900", "108", "0", "0")

    def test_discount_is_shared_across_tax_groups(self):
        parts = self.breakdown([("V", "1120"), ("E", "500"), ("Z", "380")], discount="200")
        self.assertParts(parts, "900", "108", "450", "342")
        self.assertEqual(sum(parts), money("1800"))      # what the customer pays

    def test_returns_are_negative(self):
        self.assertParts(self.breakdown([("V", "-560")]), "-500", "-60", "0", "0")

    def test_even_exchange_of_different_tax_codes(self):
        parts = self.breakdown([("V", "-560"), ("E", "560")])
        self.assertParts(parts, "-500", "-60", "560", "0")

    def test_parts_always_add_up_to_the_total(self):
        parts = self.breakdown([("V", "99.99"), ("E", "33.33")], discount="13.3320")
        self.assertEqual(sum(parts), money("133.32") - money("13.3320"))


def amounts(text, label):
    """The numbers printed on the one line that starts with `label`."""
    line, = [l for l in text.splitlines() if l.strip().startswith(label)]
    return [value.replace(",", "") for value in re.findall(r"-?[\d,]+(?:\.\d\d)?",
                                                          line.strip()[len(label):])]


class ReadingTests(_ReportData):
    EXPECTED = {
        "Void Line Item": ["560.00", "1"],
        "Void Transaction": ["1120.00", "1"],
        "Void Previous": ["1120.00", "1"],
        "Item Returns": ["1120.00", "2"],
        "Cash Withdrawal": ["500.00", "1"],
        "GROSS SALES": ["5600.00"],
        "Item Disc.": ["56.00", "1"],
        "Subtotal Disc.": ["112.00", "1"],
        "Less:Returns": ["1120.00"],
        "Total Item Sold": ["6"],      # returned pairs are not sold
        "CASH": ["3808.00", "5"],
        "CARD": ["504.00", "1"],
        "NET SALES": ["4312.00"],
        "VAT-Exempt:": ["0.00"],
        "Vatable:": ["3850.00"],
        "VAT Amount:": ["462.00"],
    }

    def check(self, text, expected):
        for label, values in expected.items():
            if label == "Total Item Sold":     # printed twice on the Z
                self.assertRegex(text, rf"{label}\s+{values[0]}\n")
            else:
                self.assertEqual(amounts(text, label), values, label)

    def test_z_reading_prints_correct_figures(self):
        self.ring_day_one()
        text = self.files("*_ZREAD_*.txt")[0].read_text(encoding="utf-8")
        self.check(text, {
            **self.EXPECTED,
            "OLD GRAND TOTAL": ["1000.00"],
            "NEW GRAND TOTAL": ["6600.00"],
        })
        self.assertEqual(POSTransNumber.objects.get().grand_tot, money("6600"))

        summary = AccountingSummary.objects.get()
        self.assertEqual((summary.old_total, summary.new_total), (money("1000"), money("6600")))
        self.assertEqual((summary.void_item_total, summary.void_trans_total,
                          summary.void_prev_total), (560, 1120, 1120))
        self.assertEqual((summary.return_total, summary.trans_disc_total,
                          summary.withdrawal_total), (1120, 112, 500))
        self.assertEqual((summary.p01_total, summary.p02_total), (3808, 504))
        self.assertEqual(summary.vatable, money("3850"))

    def test_x_reading_and_close_screen_agree_with_the_z(self):
        shown = {}

        def before_close():
            self.client.get(reverse("sales:x_reading"))
            shown.update(self.client.get(reverse("sales:to_close_session_details")).json())

        self.close_day, close = lambda: (before_close(), close()), self.close_day
        self.ring_day_one()
        x_print, z_print = (p.data.decode("utf-8", "replace") for p in self.printed[-2:])
        self.assertIn("X-Reading Report", x_print)
        self.assertNotIn("GRAND TOTAL", x_print)
        self.check(x_print, self.EXPECTED)
        self.check(z_print, self.EXPECTED)
        self.assertEqual(
            (shown["gross_sales"], shown["total_discounts"], shown["net_sales"]),
            (5600, 168, 4312))

    def test_second_session_without_sales_keeps_numbers_and_day_total(self):
        self.ring_day_one()
        last_number = POSTransNumber.objects.get().transaction_no
        self.open_day(DAY1)
        self.close_day()
        posnbr = POSTransNumber.objects.get()
        self.assertEqual(posnbr.transaction_no, last_number)   # never rewound
        self.assertEqual(posnbr.grand_tot, money("6600"))
        summary = AccountingSummary.objects.get()
        self.assertEqual((summary.old_total, summary.new_total), (money("1000"), money("6600")))

    def test_missing_posnbr_is_reported(self):
        POSTransNumber.objects.all().delete()
        with self.assertRaisesMessage(ValueError, "POSTransNumber"):
            update_z_reading_db(self.session, self.cashier)

    def test_invoice_saves_fraction_rate_and_item_tax_code(self):
        Item.objects.filter(icode="SHOEB").update(tax_code="E")
        self.scan("A"), self.scan("B")
        self.post("cart_trans_disc", {"trans_disc_pct": "10", "trans_disc_label": "Promo"})
        number = self.checkout("1512")
        header = TransactionHeader.objects.get(transaction_no=number)
        self.assertEqual(header.vat_rate, money("0.12"))
        self.assertEqual(
            (header.vatable_amount, header.vat_amount, header.vat_exempt_amount),
            (money("900"), money("108"), money("504")))

        receipt = self.client.get(reverse("sales:receipt"))
        self.assertContains(receipt, "VAT @ 12%")
        self.assertContains(receipt, "504.00")
        printed = self.printed[-1].data.decode("utf-8", "replace")
        self.assertRegex(printed, r"VAT-Exempt\s+\S*504\.00")
