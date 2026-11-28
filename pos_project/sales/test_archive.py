"""Tests for the transaction archive (sales/archive.py) and receipt reprint."""
import datetime
import json
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from auditlog import store
from auditlog.models import AuditLog, ErrorLog
from setup.pos_keys import get_pos_keys
from users.models import POSSession, POSSessionUsers

from sales import archive
from sales.templatetags.sales_tags import versioned_static
from sales.models import (
    Item,
    ItemDetail,
    POSFunction,
    POSTransNumber,
    TempTransaction,
    Tender,
    TerminalConfiguration,
    TransactionHeader,
)

DRAWER_PULSE = b"\x1b\x70"
CARD_NUMBER = "4111111111111111"


class TempArchiveMixin:
    """Point the archive at an empty temporary folder."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        override = override_settings(
            TRANSACTION_ARCHIVE_DIR=self.root,
            TRANSACTION_ARCHIVE_ENABLED=True,
            RECEIPT_REPRINT_ENABLED=True,
            RECEIPT_PRINT_ONCE=True,
        )
        override.enable()
        self.addCleanup(override.disable)

    def files(self, pattern="*"):
        return sorted(self.root.glob(f"*/{pattern}"))


class ArchiveModuleTests(TempArchiveMixin, SimpleTestCase):
    def save(self, **overrides):
        values = dict(business_date=datetime.date(2027, 1, 1), store_id="001",
                      terminal_id="001", ref="00000001", kind=archive.SALE)
        values.update(overrides)
        return archive.save_document("hello\n", b"raw", **values)

    def test_text_has_no_printer_codes_and_keeps_centering(self):
        data = (b"\x1b\x40\x1b\x61\x01STORE\n\x1b\x21\x10BIG\n\x1b\x40plain\n"
                b"\x1b\x61\x01   title   \n\x1b\x61\x00\x1b\x45\x01TOTAL\n\x1b\x45\x00"
                b"\x1b\x70\x00\x19\xfa\n\n\x1d\x56\x00")
        self.assertEqual(
            archive.escpos_to_text(data, 11),
            "   STORE\n    BIG\nplain\n   title\nTOTAL\n",
        )

    def test_saved_in_business_year_folder(self):
        path = self.save()
        self.assertEqual(path.parent.name, "2027")
        self.assertEqual(path.with_suffix(".prn").read_bytes(), b"raw")

    def test_never_overwrites(self):
        with mock.patch("sales.archive.datetime") as fake:
            fake.datetime.now.return_value = datetime.datetime(2027, 1, 1, 8, 0, 0)
            first, second = self.save(), self.save()
        self.assertNotEqual(first, second)
        self.assertTrue(second.stem.endswith("_2"))
        self.assertEqual(len(self.files("*.txt")), 2)

    def test_find_receipt_returns_newest_sale_only(self):
        self.assertIsNone(archive.find_receipt("001", "001", "00000001"))
        folder = self.root / "2027"
        folder.mkdir()
        for name in ("001-001_00000001_SALE_20270101_080000",
                     "001-001_00000001_REFUND_20270102_080000",
                     "001-001_00000002_SALE_20270103_080000"):
            (folder / f"{name}.prn").write_bytes(b"x")
        found = archive.find_receipt("001", "001", "00000001")
        self.assertIn("REFUND_20270102", found.name)

    def test_banner_goes_after_reset(self):
        data = archive.add_reprint_banner(b"\x1b\x40body", ["REPRINT"])
        self.assertTrue(data.startswith(b"\x1b\x40\x1b\x61\x01REPRINT\n"))
        self.assertTrue(data.endswith(b"body"))


class MiddleBannerTests(SimpleTestCase):
    BANNER = b"\x1b\x61\x01MID\n\x1b\x61\x00"

    def test_goes_after_divider_nearest_the_middle(self):
        raw = b"head\n-----\nitem\nitem\nitem\n-----\ntotal\nfoot\nfoot\nfoot\n\n\n\n\n"
        marked = archive.add_middle_banner(raw, ["MID"])
        self.assertIn(b"-----\n" + self.BANNER + b"total", marked)
        self.assertEqual(marked.replace(self.BANNER, b""), raw)  # nothing else changes

    def test_without_divider_uses_the_middle_line(self):
        marked = archive.add_middle_banner(b"a\nb\nc\nd\ne", ["MID"])
        self.assertEqual(marked, b"a\nb\nc\n" + self.BANNER + b"d\ne")


class VersionedStaticTests(SimpleTestCase):
    def test_version_follows_file_changes(self):
        with mock.patch("os.path.getmtime", return_value=100):
            first = versioned_static("sales/cashier.js")
        with mock.patch("os.path.getmtime", return_value=200):
            second = versioned_static("sales/cashier.js")
        self.assertEqual(first, "/static/sales/cashier.js?v=100")
        self.assertEqual(second, "/static/sales/cashier.js?v=200")

    def test_missing_file_keeps_plain_address(self):
        self.assertEqual(versioned_static("sales/nope.js"), "/static/sales/nope.js")


class _POSBase(TempArchiveMixin, TestCase):
    def setUp(self):
        super().setUp()
        store._down_until = 0.0
        users = get_user_model().objects
        self.cashier = users.create_user(username="cashier1", password="cashpass", role="cashier")
        users.create_user(username="manager1", password="mgrpass", role="manager")
        self.client.force_login(self.cashier)

        self.business_date = datetime.date.today()
        self.session = POSSession.objects.create(
            opened_by=self.cashier, terminal_id="001", store_id="001",
            business_date=self.business_date, opening_cash=Decimal("1000.00"),
        )
        POSSessionUsers.objects.create(session=self.session, user=self.cashier)

        config = TerminalConfiguration.objects.create(
            store_id="001", terminal_id="001", store_name="Test Store", print_in="FILE")
        config.headers.create(line_number=1, header_text="TEST STORE", is_capitalized=True)
        config.footers.create(line_number=1, footer_text="Come again", footer_type="both")
        config.ports.create(port_type="PRINTER", connection_type="FILE")
        config.ports.create(port_type="DRAWER", connection_type="FILE")

        Item.objects.create(icode="ITEM001", short_desc="Test Item", price=Decimal("100.00"))
        ItemDetail.objects.create(icode="ITEM001", barcode="BAR001", price=Decimal("100.00"))
        Tender.objects.create(pcode="P01", description="Cash", pallow="Y", pchange="Y")
        Tender.objects.create(pcode="P02", description="Card", pallow="Y", pchange="N", is_card=True)
        POSTransNumber.objects.create(transaction_no="00000000", grand_tot=Decimal("1000.00"))

        # Everything sent to a "printer" is collected here
        self.printed = []

        def fake_printer(_config):
            printer = archive.BufferPrinter()
            self.printed.append(printer)
            return printer, {}

        patcher = mock.patch("sales.views._get_printer", side_effect=fake_printer)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ── helpers ──────────────────────────────────────────────────────────────
    def add_item(self):
        response = self.client.post(reverse("sales:cart_add"), {"barcode": "BAR001", "qty": "1"})
        self.assertEqual(response.status_code, 200)
        return TempTransaction.objects.order_by("-rec_ctr").first()

    def pay(self, entries=None):
        if entries is None:
            entries = [{"pcode": "P01", "amount": "100.00"}]
        response = self.client.post(reverse("sales:payment_complete"),
                                    {"tender_entries": json.dumps(entries)})
        self.assertRedirects(response, reverse("sales:receipt"), fetch_redirect_response=False)
        return TransactionHeader.objects.filter(transaction_type="S").latest("id").transaction_no

    def sell(self):
        self.add_item()
        return self.pay()

    def void_previous(self, number):
        response = self.client.post(reverse("sales:cart_void_previous"),
                                    {"receipt_no": number, "manager_pin": "mgrpass"})
        self.assertEqual(response.status_code, 200, response.content)

    def only_file(self, pattern):
        found = self.files(pattern)
        self.assertEqual(len(found), 1, [p.name for p in self.files()])
        return found[0]


class SaleArchiveTests(_POSBase):
    def test_sale_saves_text_and_printer_copy(self):
        number = self.sell()
        text_file = self.only_file(f"001-001_{number}_SALE_*.txt")
        self.assertEqual(text_file.parent.name, str(self.business_date.year))
        text = text_file.read_text(encoding="utf-8")
        for expected in ("SALES INVOICE", number, "Test Item", "TOTAL", "100.00", "Come again"):
            self.assertIn(expected, text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\ndf", text)
        raw = self.only_file("*_SALE_*.prn").read_bytes()
        self.assertNotIn(DRAWER_PULSE, raw)
        self.assertEqual(self.printed, [])  # saving does not print

    def test_saved_copy_matches_printed_receipt(self):
        self.sell()
        self.client.get(reverse("sales:receipt"))
        printed = self.printed[0].data
        self.assertIn(DRAWER_PULSE, printed)  # real print still opens the drawer
        saved = self.only_file("*.prn").read_bytes()
        self.assertEqual(saved, printed.replace(b"\x1b\x70\x00\x19\xfa", b""))

    def test_refund_is_saved_as_refund(self):
        line = self.add_item()
        TempTransaction.objects.filter(pk=line.pk).update(
            tag1="R", item_price_ext=Decimal("-100.00"))
        self.pay([])
        self.only_file("*_REFUND_*.txt")
        self.only_file("*_REFUND_*.prn")

    def test_full_card_number_is_never_saved(self):
        self.add_item()
        self.pay([{
            "pcode": "P02", "amount": "100.00", "is_card": True,
            "cardholder_name": "J DOE", "card_number": CARD_NUMBER,
            "approval_code": "A1", "card_expiry": "12/30",
        }])
        self.assertNotIn(CARD_NUMBER, self.only_file("*.txt").read_text(encoding="utf-8"))
        self.assertNotIn(CARD_NUMBER.encode(), self.only_file("*.prn").read_bytes())

    def test_unwritable_folder_does_not_block_sale(self):
        blocker = self.root / "a-file"
        blocker.write_text("x")
        with override_settings(TRANSACTION_ARCHIVE_DIR=blocker / "sub"):
            number = self.sell()
        self.assertFalse(TempTransaction.objects.exists())
        error = ErrorLog.objects.get(code="ARCHIVE_FAILED")
        self.assertEqual(error.transaction_no, number)

    def test_archive_can_be_turned_off(self):
        with override_settings(TRANSACTION_ARCHIVE_ENABLED=False):
            self.sell()
        self.assertEqual(self.files(), [])

    def test_reload_prints_only_once(self):
        self.sell()
        for _ in range(2):
            self.assertEqual(self.client.get(reverse("sales:receipt")).status_code, 200)
        self.assertEqual(len(self.printed), 1)
        self.assertEqual(len(self.files("*.txt")), 1)

    def test_print_once_can_be_turned_off(self):
        self.sell()
        with override_settings(RECEIPT_PRINT_ONCE=False):
            self.client.get(reverse("sales:receipt"))
            self.client.get(reverse("sales:receipt"))
        self.assertEqual(len(self.printed), 2)

    def test_failed_print_is_retried_on_reload(self):
        self.sell()
        with mock.patch("sales.views._get_printer", side_effect=ValueError("offline")):
            self.client.get(reverse("sales:receipt"))
        self.client.get(reverse("sales:receipt"))
        self.assertEqual(len(self.printed), 1)


class VoidArchiveTests(_POSBase):
    def test_void_transaction_saved(self):
        self.add_item()
        response = self.client.post(reverse("sales:cart_void_transaction"),
                                    {"manager_pin": "mgrpass"})
        self.assertEqual(response.status_code, 200, response.content)
        text = self.only_file("*_VOIDTRANS_*.txt").read_text(encoding="utf-8")
        for expected in ("VOID TRANSACTION", "manager1", "cashier1", "Test Item", "100.00"):
            self.assertIn(expected, text)
        self.assertEqual(self.files("*.prn"), [])

    def test_void_previous_saved_and_original_unchanged(self):
        number = self.sell()
        original = self.only_file("*_SALE_*.txt").read_bytes()
        self.void_previous(number)
        text = self.only_file(f"*_{number}_VOIDPREV_*.txt").read_text(encoding="utf-8")
        self.assertIn("VOID PREVIOUS TRANSACTION", text)
        self.assertIn("Test Item", text)
        self.assertEqual(self.only_file("*_SALE_*.txt").read_bytes(), original)


class ZReadingArchiveTests(_POSBase):
    def close(self):
        response = self.client.post(reverse("sales:close_session"), {"closing_cash": "1100"})
        self.assertRedirects(response, reverse("pos_logout"), fetch_redirect_response=False)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, POSSession.STATUS_CLOSED)
        return [str(message) for message in get_messages(response.wsgi_request)]

    def test_z_reading_saved_with_correct_grand_totals(self):
        self.sell()
        self.close()
        name = f"001-001_S{self.session.id:06d}_ZREAD_[0-9]*"
        text_file = self.only_file(f"{name}.txt")
        self.assertEqual(text_file.parent.name, str(self.business_date.year))
        lines = text_file.read_text(encoding="utf-8").splitlines()
        old = next(line for line in lines if line.startswith("OLD GRAND TOTAL"))
        new = next(line for line in lines if line.startswith("NEW GRAND TOTAL"))
        self.assertTrue(old.endswith("1,000.00"), old)
        self.assertTrue(new.endswith("1,100.00"), new)
        self.assertEqual(POSTransNumber.objects.get().grand_tot, Decimal("1100.00"))
        # the file holds exactly what went to the printer
        self.assertEqual(self.only_file(f"{name}.prn").read_bytes(), self.printed[-1].data)

    def test_failed_print_saves_unprinted_copy_and_closes(self):
        self.sell()
        with mock.patch("sales.views._get_printer", side_effect=ValueError("offline")):
            shown = self.close()
        self.assertIn("Z-Reading could not be printed: offline", shown[0])
        self.only_file("*_ZREAD_UNPRINTED_*.txt")
        self.only_file("*_ZREAD_UNPRINTED_*.prn")
        # The day still counts; the saved Z can be reprinted from Reports.
        self.assertEqual(POSTransNumber.objects.get().grand_tot, Decimal("1100.00"))

    def test_invalid_closing_cash_shows_error_and_keeps_session_open(self):
        response = self.client.post(reverse("sales:close_session"), {"closing_cash": "-1"})
        self.assertRedirects(response, reverse("sales:pos_cashier"), fetch_redirect_response=False)
        self.assertEqual([str(m) for m in get_messages(response.wsgi_request)],
                         ["Closing cash cannot be negative."])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, POSSession.STATUS_OPEN)

    def test_unwritable_folder_does_not_block_close(self):
        blocker = self.root / "a-file"
        blocker.write_text("x")
        with override_settings(TRANSACTION_ARCHIVE_DIR=blocker / "sub"):
            self.close()
        self.assertTrue(ErrorLog.objects.filter(code="ARCHIVE_FAILED").exists())

    def test_z_reading_view_still_prints_without_saving(self):
        response = self.client.get(reverse("sales:z_reading"))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn(b"Z-Reading Report", self.printed[0].data)
        self.assertEqual(self.files(), [])


class ReprintTests(_POSBase):
    def reprint(self, number, pin="mgrpass"):
        return self.client.post(reverse("sales:receipt_reprint"),
                                {"receipt_no": number, "manager_pin": pin})

    def test_reprint_marks_copy_and_audits(self):
        number = self.sell()
        saved = self.only_file("*.prn")
        original = saved.read_bytes()

        response = self.reprint(str(int(number)))  # leading zeros are optional

        self.assertEqual(response.status_code, 200, response.content)
        data = self.printed[0].data
        self.assertIn(b"*** REPRINT ***", data)
        self.assertIn(b"Approved: manager1", data)
        self.assertNotIn(b"VOIDED", data)
        self.assertNotIn(DRAWER_PULSE, data)
        self.assertEqual(data.count(b"*** REPRINT ***"), 2)  # top and middle
        self.assertEqual(saved.read_bytes(), original)
        row = AuditLog.objects.get(action="RECEIPT_REPRINT")
        self.assertEqual((row.transaction_no, row.approver_username), (number, "manager1"))

        copy = self.only_file(f"*_{number}_REPRINT_*.txt").read_text(encoding="utf-8")
        for expected in ("*** REPRINT ***", "Approved: manager1", "SALES INVOICE", "Test Item"):
            self.assertIn(expected, copy)
        self.assertNotIn(chr(27), copy)  # no printer codes
        middle = copy.rindex("*** REPRINT ***")
        self.assertTrue(copy.index("Test Item") < middle < copy.index("TOTAL"), copy)

    def test_wrong_pin(self):
        number = self.sell()
        self.assertEqual(self.reprint(number, pin="nope").status_code, 403)
        self.assertEqual(self.reprint(number, pin="cashpass").status_code, 403)
        self.assertEqual(self.printed, [])

    def test_missing_or_unknown_number(self):
        self.assertEqual(self.reprint("").status_code, 400)
        self.assertEqual(self.reprint("999").status_code, 404)

    def test_voided_only_after_void_previous(self):
        self.add_item()
        second = self.add_item()
        response = self.client.post(reverse("sales:cart_void_item"), {"rec_ctr": int(second.rec_ctr)})
        self.assertEqual(response.status_code, 200, response.content)
        number = self.pay()

        self.reprint(number)
        self.assertNotIn(b"VOIDED", self.printed[-1].data)

        self.void_previous(number)
        self.reprint(number)
        self.assertEqual(self.printed[-1].data.count(b"*** VOIDED ***"), 2)

    def test_printer_failure_is_reported(self):
        number = self.sell()
        with mock.patch("sales.views._get_printer", side_effect=ValueError("offline")):
            response = self.reprint(number)
        self.assertEqual(response.status_code, 500)
        self.assertTrue(ErrorLog.objects.filter(code="PRINTER_FAIL").exists())
        self.assertEqual(self.files("*_REPRINT_*"), [])
        self.assertFalse(AuditLog.objects.filter(action="RECEIPT_REPRINT").exists())

    def test_reprint_can_be_turned_off(self):
        number = self.sell()
        with override_settings(RECEIPT_REPRINT_ENABLED=False):
            self.assertEqual(self.reprint(number).status_code, 404)
        self.assertEqual(self.printed, [])


class ReprintScreenTests(_POSBase):
    def setUp(self):
        super().setUp()
        POSFunction.objects.create(code="pSmanKey", desc="Reprint Transactions", key_code="Q")

    def test_key_loads_although_spelling_differs(self):
        self.assertEqual(get_pos_keys()["pSManKey"], "Q")

    def test_button_and_key_on_cashier_screen(self):
        page = self.client.get(reverse("sales:pos_cashier")).content.decode()
        self.assertIn("window.triggerReprint()", page)
        self.assertIn('sman: "Q"', page)
        self.assertRegex(page, r'src="/static/sales/cashier\.js\?v=\d+"')

    def test_hidden_when_turned_off(self):
        with override_settings(RECEIPT_REPRINT_ENABLED=False):
            page = self.client.get(reverse("sales:pos_cashier")).content.decode()
        self.assertNotIn("window.triggerReprint()", page)
        self.assertIn('sman: ""', page)
