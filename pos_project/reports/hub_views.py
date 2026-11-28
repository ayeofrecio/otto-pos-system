"""
The Reports page: hub, on-screen / PDF / CSV reports, Z history and X-Reading.

All pages are for managers. Only the X-Reading and the Z reprint use the
printer; nothing here changes sales data.
"""
import datetime

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_POST

from auditlog.api import audit, log_exception
from auditlog.constants import Action, Code, Kind
from sales import archive, reprint_views
from sales import views as pos
from sales.models import TerminalConfiguration
from users.decorators import manager_required
from users.models import POSSession

from .export import csv_response
from .pdf.table_pdf import build_table_pdf
from .services import bir_reports, common, health, z_history
from .services.registry import REPORTS
from .services.table import BLANK, MONEY, NUMERIC, format_value, row_texts, total_texts

PREVIEW_ROWS = 500          # on screen only; PDF and CSV always hold every row
SESSION_ROWS = 31

TILES = (
    ("net", "Net sales"), ("gross", "Gross sales"), ("vat", "VAT"),
    ("returns", "Returns"), ("voids", "Voids"),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _filters(request):
    return common.parse_filters(
        request.GET, store_id=pos.STORE_ID, terminal_id=pos.TERMINAL_ID,
        today=datetime.date.today(),
    )


def _query(date_from, date_to, terminal) -> str:
    return urlencode({"date_from": date_from, "date_to": date_to, "terminal": terminal})


def _page(request, template, filters, error="", **context):
    """Render a Reports page with the filter bar."""
    context.update(
        filters=filters,
        error=error,
        query=_query(filters.date_from, filters.date_to, filters.terminal_id),
        presets=[
            (label, _query(start, end, filters.terminal_id),
             (start, end) == (filters.date_from, filters.date_to))
            for label, start, end in common.date_presets(datetime.date.today())
        ],
        terminals=TerminalConfiguration.objects.filter(store_id=filters.store_id)
        .values_list("terminal_id", flat=True),
    )
    return render(request, template, context, status=400 if error else 200)


def _audit_run(name, filters, output):
    audit(Action.REPORT_RUN, report=name, format=output,
          date_from=filters.date_from.isoformat(), date_to=filters.date_to.isoformat(),
          terminal_filter=filters.terminal_id or "all")


def _heading(request, filters):
    """(identity, text lines) printed at the top of a report."""
    terminal = filters.terminal_id or "All"
    identity = {
        **common.terminal_identity(filters.store_id, filters.terminal_id or pos.TERMINAL_ID),
        "store_id": filters.store_id,
        "terminal_id": terminal,
    }
    user = request.user.get_full_name() or request.user.get_username()
    lines = [
        " | ".join((f"Branch: {identity['branch']}", f"Store: {filters.store_id}",
                    f"Terminal: {terminal}", f"MIN: {BLANK}", f"Serial No.: {BLANK}")),
        f"Period: {filters.date_from} to {filters.date_to}",
        f"Generated: {datetime.datetime.now():%Y-%m-%d %H:%M} | By: {user}",
    ]
    return identity, lines


def _cells(report, texts):
    return [(text, column.kind in NUMERIC) for column, text in zip(report.columns, texts)]


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

@manager_required
def home(request):
    filters, error = _filters(request)
    context = {"reports": REPORTS.values()}
    if not error:
        summary = bir_reports.build_sales_summary(filters)
        context.update(
            tiles=[(label, format_value(summary.totals.get(key, 0), MONEY))
                   for key, label in TILES],
            has_data=bool(summary.rows),
            checks=health.run_checks(filters) if summary.rows else [],
            sessions=common.for_terminal(POSSession.objects, filters)
            .filter(business_date__range=(filters.date_from, filters.date_to))
            .select_related("opened_by")
            .order_by("-business_date", "-id")[:SESSION_ROWS],
        )
    return _page(request, "reports/home.html", filters, error, **context)


@manager_required
def run_report(request, slug):
    """GET /reports/<slug>/?date_from&date_to&terminal&fmt=pdf|csv"""
    definition = REPORTS.get(slug)
    if definition is None:
        raise Http404("Unknown report.")

    filters, error = _filters(request)
    if error:
        return _page(request, "reports/report.html", filters, error, definition=definition)

    output = request.GET.get("fmt", "").lower()
    if output not in ("pdf", "csv"):
        output = "screen"
    period = filters.whole_months() if definition.monthly else filters
    report = definition.build(period)
    _audit_run(slug, period, output)

    filename = (f"{slug}_{period.store_id}-{period.terminal_id or 'all'}"
                f"_{period.date_from}_{period.date_to}.{output}")
    if output == "csv":
        return csv_response(filename, report)

    identity, meta_lines = _heading(request, period)
    if output == "pdf":
        pdf = build_table_pdf(definition.title.upper(), report,
                              identity=identity, meta_lines=meta_lines)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response

    totals = total_texts(report)
    return _page(
        request, "reports/report.html", filters,
        definition=definition, report=report, identity=identity, meta_lines=meta_lines,
        rows=[_cells(report, row_texts(report, row)) for row in report.rows[:PREVIEW_ROWS]],
        totals=_cells(report, totals) if totals else [],
        summary=[(label, format_value(amount, MONEY)) for label, amount in report.summary],
        hidden_rows=max(len(report.rows) - PREVIEW_ROWS, 0),
    )


@manager_required
def z_list(request):
    filters, error = _filters(request)
    entries = [] if error else z_history.list_entries(filters)
    if not error:
        _audit_run("z-history", filters, "screen")
    return _page(request, "reports/z_list.html", filters, error, entries=entries)


def _z_entry(name):
    entry = z_history.find_entry(name, pos.STORE_ID)
    if entry is None:
        raise Http404("Z-Reading not found.")
    return entry


@manager_required
def z_view(request, name):
    entry = _z_entry(name)
    audit(Action.REPORT_RUN, report="z-view", session_id=entry.session_id, file=entry.name)
    return render(request, "reports/z_view.html", {"entry": entry, "text": entry.text()})


@manager_required
@require_POST
def z_reprint(request, name):
    """Print a saved Z-Reading again, marked REPRINT. The saved file is not changed."""
    entry = _z_entry(name)
    back = redirect("z_view", name=name)

    manager = pos._verify_manager_pin(request.POST.get("manager_pin", ""))
    if not manager:
        messages.error(request, "Manager PIN is invalid.")
        return back

    try:
        data = archive.add_middle_banner(entry.raw_path.read_bytes(), ["*** REPRINT ***"])
        data = archive.add_reprint_banner(
            data, reprint_views.reprint_banner(request, manager))
        terminal_config = reprint_views.send_to_printer(data)
    except Exception as e:
        log_exception(Kind.DEVICE, Code.PRINTER_FAIL, f"Z-Reading reprint failed: {e}",
                      exc=e, entity="z_reading", entity_id=entry.session_id)
        messages.error(request, "Reprint failed. Check the printer.")
        return back

    audit(Action.Z_REPRINT, session_id=entry.session_id,
          approver=manager.username, file=entry.name)
    reprint_views.file_reprint_copy(
        data, f"S{entry.session_id:06d}", terminal_config=terminal_config,
        business_date=entry.business_date,
        store_id=entry.store_id, terminal_id=entry.terminal_id,
    )
    messages.success(request, "Z-Reading reprinted.")
    return back


@manager_required
@require_POST
def x_reading(request):
    """Print an X-Reading of this terminal's open session. The session stays open."""
    session = pos._get_terminal_session(pos.STORE_ID, pos.TERMINAL_ID)
    if not session:
        messages.error(request, "There is no open session on this terminal.")
    else:
        try:
            pos._do_print_x_reading(session, request.user)
        except Exception as e:
            log_exception(Kind.DEVICE, Code.PRINTER_FAIL, f"X-Reading print error: {e}",
                          exc=e, entity="x_reading", entity_id=session.id)
            messages.error(request, f"X-Reading print error: {e}")
        else:
            audit(Action.X_READ, session_id=session.id)
            messages.success(request, "X-Reading printed. The session is still open.")
    return redirect(reverse("reports_home"))
