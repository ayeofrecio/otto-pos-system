"""
Automated version of docs/REPORTS_QA_TEST_PLAN.md.

The Day 1 / Day 2 scripts (C1, C2) are rung up through the real POS views, then
every report is checked against the figures in the plan.
"""
import datetime
import hashlib
import json
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase
from django.urls import reverse

from auditlog.models import AuditLog
from sales.models import (
    AccountingSummary,
    Item,
    ItemDetail,
    POSTransNumber,
    TempTransaction,
    TerminalConfiguration,
    TransactionHeader,
    TransactionItem,
    Payment,
)
from sales.test_archive import _POSBase
from users.models import POSSession, POSSessionUsers

from reports.export import csv_response
from reports.services import bir_reports, common, health
from reports.services.registry import REPORTS
from reports.services.table import BLANK, MONEY, Column, Report

DAY1 = datetime.date(2027, 3, 10)
DAY2 = datetime.date(2027, 3, 11)


def money(text):
    return Decimal(text)


class _ReportData(_POSBase):
    """Rings up the QA test days."""

    def setUp(self):
        super().setUp()
        self.today = DAY1
        patcher = mock.patch("sales.views.get_business_date",
                             side_effect=lambda *a: self.today)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Stored as a percentage, as in the seeded setup.
        TerminalConfiguration.objects.update(vat=Decimal("12"))

        for code, barcode, price in (("SHOEA", "A", "1120.00"), ("SHOEB", "B", "560.00")):
            Item.objects.create(icode=code, short_desc=code, price=money(price))
            ItemDetail.objects.create(icode=code, barcode=barcode, price=money(price))
        self.session.business_date = DAY1
        self.session.save()
        self.manager = get_user_model().objects.get(username="manager1")

    # ── POS actions ──────────────────────────────────────────────────────────
    def post(self, name, data):
        response = self.client.post(reverse(f"sales:{name}"), data)
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def scan(self, barcode):
        self.post("cart_add", {"barcode": barcode, "qty": "1"})
        return TempTransaction.objects.order_by("-rec_ctr").first()

    def checkout(self, amount=None, card=False):
        entries = []
        if amount:
            entry = {"pcode": "P02" if card else "P01", "amount": amount}
            if card:
                entry.update(is_card=True, cardholder_name="J DOE", approval_code="A1",
                             card_number="4111111111111111", card_expiry="12/30")
            entries.append(entry)
        return self.pay(entries) if amount else self._refund()

    def _refund(self):
        self.client.post(reverse("sales:payment_complete"), {"tender_entries": json.dumps([])})
        return TransactionHeader.objects.filter(transaction_type="S").latest("id").transaction_no

    def import_return(self, source_si, item_code):
        line = TransactionItem.objects.get(
            header__transaction_no=source_si, header__transaction_type__in=["S"],
            item_code=item_code)
        self.post("cart_return_import", {
            "receipt_no": source_si, "manager_pin": "mgrpass",
            "item_ids": json.dumps([line.id]),
        })

    def close_day(self):
        response = self.client.post(reverse("sales:close_session"), {"closing_cash": "1000"})
        self.assertRedirects(response, reverse("pos_logout"), fetch_redirect_response=False)

    def open_day(self, date):
        self.today = date
        self.client.force_login(self.cashier)
        self.session = POSSession.objects.create(
            opened_by=self.cashier, terminal_id="001", store_id="001",
            business_date=date, opening_cash=money("1000.00"))
        POSSessionUsers.objects.create(session=self.session, user=self.cashier)

    # ── C1 / C2 ──────────────────────────────────────────────────────────────
    def ring_day_one(self):
        si = {}
        self.scan("A")
        si[1] = self.checkout("1120")                                   # T1
        self.scan("A"), self.scan("B")
        si[2] = self.checkout("1680")                                   # T2
        line = self.scan("B")
        self.post("cart_line_disc",
                  {"rec_ctr": int(line.rec_ctr), "disc_pct": "10", "disc_type": "EMP"})
        si[3] = self.checkout("504", card=True)                         # T3
        self.scan("A")
        self.post("cart_trans_disc", {"trans_disc_pct": "10", "trans_disc_label": "Employee"})
        si[4] = self.checkout("1008")                                   # T4
        self.scan("A")
        line = self.scan("B")
        self.post("cart_void_item", {"rec_ctr": int(line.rec_ctr)})          # T5
        si[5] = self.checkout("1120")
        self.scan("A")
        si[6] = TempTransaction.objects.first().transaction_no
        self.post("cart_void_transaction", {"manager_pin": "mgrpass"})  # T6
        self.void_previous(si[1])                                       # T7
        self.import_return(si[2], "SHOEB")
        si[7] = self.checkout()                                         # T8
        self.import_return(si[2], "SHOEB")
        self.scan("A")
        si[8] = self.checkout("560")                                    # T9
        self.post("cash_inout", {"movement_type": "OUT", "amount": "500", "reason": "QA"})
        self.close_day()                                                # T12
        return si

    def ring_day_two(self):
        self.open_day(DAY2)
        self.scan("A")
        number = self.checkout("1120")
        self.close_day()
        return number

    def filters(self, start=DAY1, end=DAY2, terminal="001"):
        return common.Filters("001", terminal, start, end)

    def url(self, name, *args, **params):
        query = {"date_from": DAY1, "date_to": DAY2, "terminal": "001", **params}
        text = "&".join(f"{k}={v}" for k, v in query.items())
        return f"{reverse(name, args=args)}?{text}"


class ReportFigureTests(_ReportData):
    def setUp(self):
        super().setUp()
        self.si = self.ring_day_one()
        self.last_si = self.ring_day_two()

    def test_r1_sales_summary(self):
        report = bir_reports.build_sales_summary(self.filters())
        self.assertEqual([r["date"] for r in report.rows], [DAY1, DAY2])
        day1, day2 = report.rows
        self.assertEqual((day1["beg_si"], day1["end_si"]), (self.si[1], self.si[8]))
        expected = {"gross": "5600", "item_disc": "56", "trans_disc": "112",
                    "returns": "1120", "voids": "2800", "net": "4312"}
        for key, value in expected.items():
            self.assertEqual(day1[key], money(value), key)
        self.assertEqual((day1["vatable"], day1["vat"]), (money("3850"), money("462")))
        self.assertEqual((day2["net"], day2["vat"]), (money("1120"), money("120")))
        self.assertEqual(report.totals["net"], money("5432"))
        self.assertEqual((day1["z_counter"], day2["z_counter"]), ("1", "2"))
        # The grand total grows by gross sales and carries over to the next day.
        self.assertEqual((day1["beg_gt"], day1["end_gt"]), (money("1000"), money("6600")))
        self.assertEqual((day2["beg_gt"], day2["end_gt"]), (money("6600"), money("7720")))

    def test_r2_voids(self):
        report = bir_reports.build_void(self.filters(end=DAY1))
        rows = {row["type"]: row for row in report.rows}
        self.assertEqual(len(report.rows), 3)
        self.assertEqual(rows["Void item"]["amount"], money("560"))
        self.assertEqual(rows["Void item"]["approver"], BLANK)
        self.assertEqual(rows["Void transaction"]["si"], self.si[6])
        self.assertEqual(rows["Void transaction"]["approver"], "manager1")
        self.assertEqual(rows["Void previous"]["si"], self.si[1])
        self.assertEqual(rows["Void previous"]["approver"], "manager1")
        self.assertEqual(report.totals["amount"], money("2800"))

    def test_r3_returns(self):
        report = bir_reports.build_return(self.filters(end=DAY1))
        refund, exchange = report.rows
        self.assertEqual((refund["type"], refund["si"]), ("Return", self.si[7]))
        self.assertEqual(refund["refund"], money("560"))
        self.assertEqual((exchange["type"], exchange["si"]), ("Exchange", self.si[8]))
        self.assertEqual(exchange["replacement"], money("1120"))
        for row in report.rows:
            self.assertEqual(row["original_si"], self.si[2])
            self.assertEqual(row["approver"], "manager1")
        self.assertEqual(report.totals["amount"], money("1120"))

    def test_r4_discounts(self):
        report = bir_reports.build_discount(self.filters(end=DAY1))
        found = {(r["si"], r["level"], r["base"], r["discount"]) for r in report.rows}
        self.assertEqual(found, {
            (self.si[3], "Item", money("560"), money("56")),
            (self.si[4], "Subtotal", money("1120"), money("112")),
        })
        self.assertEqual(report.totals["discount"], money("168"))
        self.assertEqual(len(report.summary), 2)

    def test_r7_ejournal(self):
        report = bir_reports.build_ejournal(self.filters(end=DAY1))
        self.assertEqual({r["si"] for r in report.rows}, set(self.si.values()))
        self.assertEqual(report.totals["invoice_total"], money("4312"))
        self.assertEqual(report.totals["void_total"], money("2800"))

    def test_r8_monthly_esales_equals_sales_summary(self):
        row, = bir_reports.build_esales(self.filters(start=DAY2, end=DAY2)).rows
        self.assertEqual(row["month"], "2027-03")
        self.assertEqual((row["gross"], row["net"]), (money("6720"), money("5432")))
        self.assertEqual((row["vatable"], row["vat"]), (money("4850"), money("582")))
        self.assertEqual(row["last_si"], self.last_si)

    def test_health_check_passes(self):
        checks = health.run_checks(self.filters())
        self.assertEqual([c.problems for c in checks], [[]] * len(checks))

    def test_health_check_flags_invoices_and_totals_saved_wrongly(self):
        TransactionHeader.objects.filter(transaction_no=self.si[4]).update(
            vat_rate=Decimal("12"), vat_amount=Decimal("1"))
        AccountingSummary.objects.filter(transaction_date=DAY2).update(
            new_total=money("9999"))
        failed = {c.title: c.problems for c in health.run_checks(self.filters()) if not c.ok}
        self.assertEqual(set(failed), {
            "VAT breakdown matches invoice totals",
            "Grand total is continuous and matches gross sales",
        })
        self.assertEqual(len(failed["VAT breakdown matches invoice totals"]), 2)

    def test_health_check_reports_gaps_and_missing_z(self):
        TransactionHeader.objects.filter(transaction_no=self.si[3]).delete()
        for path in self.files("*_ZREAD_*"):
            path.unlink()
        checks = health.run_checks(self.filters())
        self.assertIn(f"missing SI {self.si[3]}", checks[0].problems[0])
        z_check = next(c for c in checks if "Z-Reading" in c.title)
        self.assertEqual(len(z_check.problems), 2)

    def test_other_terminal_and_empty_range_have_no_rows(self):
        for definition in REPORTS.values():
            for filters in (self.filters(terminal="002"),
                            self.filters(datetime.date(2020, 1, 1), datetime.date(2020, 1, 31))):
                self.assertEqual(definition.build(filters).rows, [], definition.slug)

    def test_every_report_renders_audits_and_changes_nothing(self):
        def snapshot():
            return (TransactionHeader.objects.count(), TransactionItem.objects.count(),
                    Payment.objects.count(), POSTransNumber.objects.get().grand_tot,
                    list(AccountingSummary.objects.values_list("new_total", flat=True)))

        before = snapshot()
        self.client.force_login(self.manager)
        for slug in REPORTS:
            screen = self.client.get(self.url("report_run", slug))
            self.assertContains(screen, "TEST STORE")
            pdf = self.client.get(self.url("report_run", slug, fmt="pdf"))
            self.assertTrue(pdf.content.startswith(b"%PDF"), slug)
            sheet = self.client.get(self.url("report_run", slug, fmt="csv"))
            self.assertIn(f"{slug}_001-001_", sheet["Content-Disposition"])
            lines = sheet.content.decode("utf-8-sig").splitlines()
            self.assertGreater(len(lines), 1, slug)
            empty = self.client.get(self.url("report_run", slug, fmt="pdf", terminal="002"))
            self.assertTrue(empty.content.startswith(b"%PDF"), slug)
        self.assertEqual(snapshot(), before)
        runs = AuditLog.objects.filter(action="REPORT_RUN")
        self.assertEqual(runs.count(), len(REPORTS) * 4)
        self.assertEqual({r.details["report"] for r in runs}, set(REPORTS))

    def test_hub_and_series_report(self):
        self.client.force_login(self.manager)
        hub = self.client.get(self.url("reports_home"))
        for text in ("BIR Health Check", "BIR Sales Summary", "Z-Reading History",
                     "SC/PWD", "5,432.00"):
            self.assertContains(hub, text)
        series = self.client.get(f"{reverse('series_report')}?session_id={self.session.id}")
        self.assertTrue(series.content.startswith(b"%PDF"))

    def test_z_history_view_and_reprint(self):
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(self.url("z_history")), "Printed", count=3)
        raw = sorted(self.files("*_ZREAD_*.prn"))[0]
        digest = hashlib.sha256(raw.read_bytes()).hexdigest()
        self.assertContains(self.client.get(reverse("z_view", args=[raw.stem])), "Z-Reading")
        printed = len(self.printed)

        reprint = reverse("z_reprint", args=[raw.stem])
        self.client.post(reprint, {"manager_pin": "wrong"})
        self.assertEqual(len(self.printed), printed)
        self.assertTrue(AuditLog.objects.filter(action="MANAGER_PIN_FAIL").exists())

        self.client.post(reprint, {"manager_pin": "mgrpass"})
        self.assertIn(b"*** REPRINT ***", self.printed[-1].data)
        self.assertIn(b"Approved: manager1", self.printed[-1].data)
        self.assertEqual(hashlib.sha256(raw.read_bytes()).hexdigest(), digest)
        self.assertTrue(AuditLog.objects.filter(action="Z_REPRINT").exists())
        self.assertEqual(len(self.files("*_REPRINT_*.txt")), 1)

    def test_unknown_z_file_is_not_served(self):
        self.client.force_login(self.manager)
        for name in ("nope", "..", "001-001_00000001_SALE_20270101_080000"):
            response = self.client.get(f"/reports/z-history/{name}/")
            self.assertEqual(response.status_code, 404, name)


class ReportAccessTests(_ReportData):
    def test_cashier_is_refused_everywhere_and_sees_no_button(self):
        for path in ("/reports/", "/reports/void/", "/reports/z-history/",
                     "/reports/series/?session_id=1"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn(reverse("pos_login"), response["Location"])
        self.assertEqual(self.client.post(reverse("x_reading_report")).status_code, 302)
        self.assertEqual(self.printed, [])
        self.assertNotContains(self.client.get(reverse("sales:pos_cashier")), "reports-btn")

    def test_manager_sees_the_button(self):
        POSSessionUsers.objects.create(session=self.session, user=self.manager)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(reverse("sales:pos_cashier")), 'id="reports-btn"')

    def test_x_reading_prints_and_keeps_session_open(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("x_reading_report"), follow=True)
        self.assertContains(response, "X-Reading printed")
        self.assertEqual(len(self.printed), 1)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, POSSession.STATUS_OPEN)

        self.session.status = POSSession.STATUS_CLOSED
        self.session.save()
        response = self.client.post(reverse("x_reading_report"), follow=True)
        self.assertContains(response, "no open session")

    def test_bad_dates_give_a_message(self):
        self.client.force_login(self.manager)
        for params in ({"date_from": "2027-13-01"},
                       {"date_from": "2027-03-11", "date_to": "2027-03-10"}):
            for name, args in (("reports_home", ()), ("report_run", ("void",))):
                response = self.client.get(reverse(name, args=args), params)
                self.assertEqual(response.status_code, 400)
                self.assertIn("alert", response.content.decode())


class CsvSafetyTests(SimpleTestCase):
    def test_formulas_are_neutralised_but_negative_amounts_stay_numbers(self):
        report = Report(
            [Column("item", "Item"), Column("amount", "Amount", MONEY)],
            [{"item": "=HYPERLINK(1)", "amount": Decimal("-1560")}],
        )
        text = csv_response("x.csv", report).content.decode("utf-8-sig")
        self.assertIn("'=HYPERLINK(1),-1560.00", text)
