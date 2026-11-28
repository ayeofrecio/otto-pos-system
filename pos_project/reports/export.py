"""CSV download of a Report."""
import csv

from django.http import HttpResponse

from .services.table import MONEY, NUMERIC, format_value, row_texts, total_texts

# Excel runs a cell that starts with one of these as a formula.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def safe_text(text: str) -> str:
    """Stop spreadsheet software treating typed-in text as a formula."""
    return f"'{text}" if text.startswith(FORMULA_STARTS) else text


def _safe_row(report, cells):
    """Neutralise formulas in text cells; numbers (also negative) stay numbers."""
    return [
        cell if column.kind in NUMERIC else safe_text(cell)
        for column, cell in zip(report.columns, cells)
    ]


def csv_response(filename, report) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.write("﻿")                       # lets Excel read UTF-8
    writer = csv.writer(response)
    writer.writerow([c.label for c in report.columns])
    for row in report.rows:
        writer.writerow(_safe_row(report, row_texts(report, row, grouped=False)))
    if totals := total_texts(report, grouped=False):
        writer.writerow(totals)
    if report.summary:
        writer.writerow([])
        for label, amount in report.summary:
            writer.writerow([safe_text(label), format_value(amount, MONEY, grouped=False)])
    return response
