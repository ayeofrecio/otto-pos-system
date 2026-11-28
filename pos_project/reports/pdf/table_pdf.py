"""PDF of any tabular Report (see services/table.py)."""
from xml.sax.saxutils import escape

from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from ..services.table import MONEY, NUMERIC, TEXT, format_value, row_texts, total_texts
from .base import (
    COLOR_GRID,
    COLOR_HEADER_BG,
    COLOR_ROW_ALT,
    COLOR_TOTAL_BG,
    MARGIN_LEFT,
    MARGIN_RIGHT,
    PAPER_MAP,
    build_header_block,
    build_no_data_block,
    build_pdf,
    build_signature_block,
    make_styles,
)

PADDING = 3
MAX_TEXT_WIDTH = 55 * mm
MAX_STRETCH = 1.6        # how far a narrow table is widened


def _cell_styles(styles, size):
    """The shared cell styles at this table's font size."""
    return {
        name: ParagraphStyle(f"{name}_{size}", parent=styles[name],
                             fontSize=size, leading=size + 1.5)
        for name in ("table_header", "cell_left", "cell_right", "total_value", "total_label")
    }


def _column_widths(report, body, usable, size):
    """Numbers and dates keep their natural width; text columns share the rest."""
    natural, flexible = [], []
    for index, column in enumerate(report.columns):
        longest_word = max(column.label.split(), key=len)
        width = max(
            [stringWidth(longest_word, "Helvetica-Bold", size)]
            + [stringWidth(row[index], "Helvetica-Bold", size) for row in body]
        ) + 2 * PADDING + 1
        if column.kind == TEXT:
            width = min(width, MAX_TEXT_WIDTH)
            flexible.append(index)
        natural.append(width)

    fixed = sum(w for i, w in enumerate(natural) if i not in flexible)
    wanted = sum(natural[i] for i in flexible)
    if flexible and fixed + wanted > usable and usable - fixed > wanted * 0.4:
        share = (usable - fixed) / wanted
        return [w * share if i in flexible else w for i, w in enumerate(natural)]
    scale = min(MAX_STRETCH, usable / sum(natural))
    return [w * scale for w in natural]


def _table(report, styles, usable):
    size = 6.5 if len(report.columns) > 12 else 8
    cell = _cell_styles(styles, size)
    body = [row_texts(report, row) for row in report.rows]
    totals = total_texts(report)

    def paragraphs(texts, text_style, number_style):
        return [
            Paragraph(escape(text), cell[number_style if c.kind in NUMERIC else text_style])
            for c, text in zip(report.columns, texts)
        ]

    data = [[Paragraph(escape(c.label), cell["table_header"]) for c in report.columns]]
    data += [paragraphs(texts, "cell_left", "cell_right") for texts in body]
    commands = [
        ("GRID", (0, 0), (-1, -1), 0.5, COLOR_GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), PADDING),
        ("RIGHTPADDING", (0, 0), (-1, -1), PADDING),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [None, COLOR_ROW_ALT]),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_HEADER_BG),
    ]
    if totals:
        data.append(paragraphs(totals, "total_label", "total_value"))
        commands.append(("BACKGROUND", (0, -1), (-1, -1), COLOR_TOTAL_BG))

    widths = _column_widths(report, body + ([totals] if totals else []), usable, size)
    table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle(commands))
    return table


def _summary_table(report, styles):
    data = [
        [Paragraph(escape(label), styles["summary_label"]),
         Paragraph(format_value(amount, MONEY), styles["summary_value"])]
        for label, amount in report.summary
    ]
    table = Table(data, colWidths=[180, 80], hAlign="RIGHT")
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, COLOR_GRID)]))
    return table


def build_table_pdf(title, report, *, identity, meta_lines, paper="long") -> bytes:
    """
    identity:   dict with header_lines, store_id, terminal_id
    meta_lines: plain-text lines printed under the title (date range, user…)
    """
    page_size = PAPER_MAP.get(paper, PAPER_MAP["long"])
    page_width = page_size[0]
    styles = make_styles()

    header = {**identity, "header_lines": [escape(t) for t in identity["header_lines"]]}
    story = build_header_block(header, styles, escape(title))
    story += [Paragraph(escape(line), styles["meta_label"]) for line in meta_lines]
    story.append(Spacer(1, 6))

    if report.rows:
        story.append(_table(report, styles, page_width - MARGIN_LEFT - MARGIN_RIGHT))
        if report.summary:
            story += [Spacer(1, 8), _summary_table(report, styles)]
    else:
        story += build_no_data_block(styles, "No data for the selected filters.")

    if report.notes:
        story.append(Spacer(1, 8))
        story += [Paragraph(escape(note), styles["meta_label"]) for note in report.notes]

    story += build_signature_block(styles, page_width)
    return build_pdf(story, page_size)
