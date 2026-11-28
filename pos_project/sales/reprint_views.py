"""
Receipt reprint: sends a saved receipt (see sales/archive.py) back to the
printer with a REPRINT banner. The saved files are never changed.
"""
import datetime

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from auditlog.api import audit, log_exception
from auditlog.constants import Action, Code, Kind

from . import archive, views
from .decorators import require_open_session
from .models import Payment


def _error(message, status):
    return JsonResponse({"ok": False, "error": message}, status=status)


def _was_voided(transaction_no):
    """
    True when "Void Previous" stamped this sale with return_code "V".
    Line-item voids use the same code but never have payments.
    """
    return Payment.objects.filter(
        header__store_id=views.STORE_ID,
        header__terminal_id=views.TERMINAL_ID,
        header__transaction_no=transaction_no,
        header__return_code="V",
    ).exists()


def reprint_banner(request, manager, *extra) -> list:
    """The lines printed at the top of any reprinted document."""
    return [
        "*** REPRINT ***",
        f"Reprinted: {datetime.datetime.now():%m/%d/%Y %I:%M %p}",
        f"By: {request.user.username}",
        f"Approved: {manager.username}",
        *extra,
    ]


def send_to_printer(data: bytes):
    """Print saved bytes. Returns the terminal configuration used."""
    terminal_config = views._get_terminal_config()
    printer, _ = views._get_printer(terminal_config)
    try:
        printer.write(data)
    finally:
        printer.close()
    return terminal_config


def file_reprint_copy(data, ref, *, terminal_config, business_date, store_id, terminal_id):
    """Keep a readable copy of what was just reprinted. Never raises."""
    def build():
        width = views._get_paper_width(terminal_config)
        return archive.escpos_to_text(data, width), None

    archive.archive_document(
        archive.REPRINT, ref, business_date=business_date,
        store_id=store_id, terminal_id=terminal_id, build=build,
    )


@login_required
@require_open_session
@require_http_methods(["POST"])
def receipt_reprint(request):
    """POST receipt_no + manager_pin → print a copy marked REPRINT."""
    if not settings.RECEIPT_REPRINT_ENABLED:
        return _error("Reprint is turned off", 404)

    manager = views._verify_manager_pin(request.POST.get("manager_pin", ""))
    if not manager:
        return _error("Manager PIN is invalid", 403)

    transaction_no = views._normalize_transaction_no(request.POST.get("receipt_no", ""))
    if transaction_no == "00000000":
        return _error("Receipt number is required", 400)

    try:
        saved_file = archive.find_receipt(views.STORE_ID, views.TERMINAL_ID, transaction_no)
        if saved_file is None:
            return _error(f"No saved receipt for #{transaction_no}", 404)

        title = "*** REPRINT ***"
        voided = ["*** VOIDED ***"] if _was_voided(transaction_no) else []
        data = saved_file.read_bytes()
        data = archive.add_middle_banner(data, [title, *voided])
        data = archive.add_reprint_banner(data, reprint_banner(request, manager, *voided))
        terminal_config = send_to_printer(data)
    except Exception as e:
        log_exception(Kind.DEVICE, Code.PRINTER_FAIL, f"Receipt reprint failed: {e}",
                      exc=e, entity="receipt", entity_id=transaction_no,
                      transaction_no=transaction_no)
        return _error("Reprint failed. Check the printer.", 500)

    audit(Action.RECEIPT_REPRINT, transaction_no=transaction_no,
          approver=manager.username, file=saved_file.name)

    file_reprint_copy(
        data, transaction_no, terminal_config=terminal_config,
        business_date=views.get_current_session(request).business_date,
        store_id=views.STORE_ID, terminal_id=views.TERMINAL_ID,
    )
    return JsonResponse({"ok": True, "receipt_no": transaction_no})
