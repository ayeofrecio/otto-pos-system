"""
reports/pdf/base.py

Pieces shared by every ReportLab report: paper sizes, colours, text styles,
page footer, store header, signature lines and the document builder.
"""

import io
from datetime import datetime
from decimal import Decimal

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER, LEGAL, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.enums import TA_CENTER, TA_RIGHT, TA_LEFT
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    HRFlowable,
)
from reportlab.pdfgen import canvas as rl_canvas


# ---------------------------------------------------------------------------
# Constants — colours
# ---------------------------------------------------------------------------
COLOR_HEADER_BG   = colors.HexColor("#1a1a2e")   # dark navy — table header
COLOR_HEADER_TEXT = colors.white
COLOR_ROW_ALT     = colors.HexColor("#f5f5f5")   # alternating row tint
COLOR_GRID        = colors.HexColor("#cccccc")
COLOR_TOTAL_BG    = colors.HexColor("#e0e0e0")
COLOR_SUMMARY_BG  = colors.HexColor("#f0f0f0")
COLOR_RULE        = colors.HexColor("#333333")


# ---------------------------------------------------------------------------
# Paper size map
# ---------------------------------------------------------------------------
PAPER_MAP = {
    "a4":     landscape(A4),
    "letter": landscape(LETTER),
    "long":   landscape(LEGAL),   # "long" bond / legal
}
DEFAULT_PAPER = "letter"

# Margins
MARGIN_TOP    = 5 * mm
MARGIN_BOTTOM = 16 * mm   # slightly more for page number
MARGIN_LEFT   = 12 * mm
MARGIN_RIGHT  = 12 * mm


# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------
def make_styles():
    return {
        "header_store": ParagraphStyle(
            "header_store",
            fontName="Helvetica-Bold",
            fontSize=12,
            leading=15,
            alignment=TA_CENTER,
        ),
        "header_line": ParagraphStyle(
            "header_line",
            fontName="Helvetica",
            fontSize=8.5,
            leading=11,
            alignment=TA_CENTER,
        ),
        "report_title": ParagraphStyle(
            "report_title",
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            alignment=TA_CENTER,
            spaceAfter=4,
        ),
        "meta_label": ParagraphStyle(
            "meta_label",
            fontName="Helvetica",
            fontSize=9.2,
            leading=11,
            alignment=TA_LEFT,
        ),
        "meta_label_right": ParagraphStyle(
            "meta_label_right",
            fontName="Helvetica",
            fontSize=9.2,
            leading=11,
            alignment=TA_RIGHT,
        ),
        "table_header": ParagraphStyle(
            "table_header",
            fontName="Helvetica-Bold",
            fontSize=9.1,
            leading=9,
            alignment=TA_CENTER,
            textColor=colors.white,
        ),
        "cell_center": ParagraphStyle(
            "cell_center",
            fontName="Helvetica",
            fontSize=9.1,
            leading=9,
            alignment=TA_CENTER,
        ),
        "cell_left": ParagraphStyle(
            "cell_left",
            fontName="Helvetica",
            fontSize=9.1,
            leading=9,
            alignment=TA_LEFT,
        ),
        "cell_right": ParagraphStyle(
            "cell_right",
            fontName="Helvetica",
            fontSize=9.1,
            leading=9,
            alignment=TA_RIGHT,
        ),
        "cell_wrap": ParagraphStyle(
            "cell_wrap",
            fontName="Helvetica",
            fontSize=9.1,
            leading=9,
            alignment=TA_LEFT,
            wordWrap="LTR",
        ),
        "total_label": ParagraphStyle(
            "total_label",
            fontName="Helvetica-Bold",
            fontSize=9.1,
            leading=10,
            alignment=TA_RIGHT,
        ),
        "total_value": ParagraphStyle(
            "total_value",
            fontName="Helvetica-Bold",
            fontSize=9.1,
            leading=10,
            alignment=TA_RIGHT,
        ),
        "summary_label": ParagraphStyle(
            "summary_label",
            fontName="Helvetica-Bold",
            fontSize=9.2,
            leading=11,
            alignment=TA_RIGHT,
        ),
        "summary_value": ParagraphStyle(
            "summary_value",
            fontName="Helvetica",
            fontSize=9.2,
            leading=11,
            alignment=TA_RIGHT,
        ),
        "sig_label": ParagraphStyle(
            "sig_label",
            fontName="Helvetica",
            fontSize=7.5,
            leading=10,
            alignment=TA_CENTER,
        ),
        "inv_summary_label": ParagraphStyle(
            "inv_summary_label",
            fontName="Helvetica-Bold",
            fontSize=9.1,
            leading=9,
            alignment=TA_RIGHT,
        ),
        "inv_summary_value": ParagraphStyle(
            "inv_summary_value",
            fontName="Helvetica-Bold",
            fontSize=9.1,
            leading=9,
            alignment=TA_RIGHT,
        ),
        "inv_si_no": ParagraphStyle(
            "inv_si_no",
            fontName="Helvetica-Bold",
            fontSize=9.1,
            leading=9,
            alignment=TA_CENTER,
        ),
    }


# ---------------------------------------------------------------------------
# Numbered Canvas — adds page number + print timestamp to every page
# ---------------------------------------------------------------------------
class _NumberedCanvas(rl_canvas.Canvas):
    """Draws page N of M footer after the document is fully built."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_footer(total)
            rl_canvas.Canvas.showPage(self)
        rl_canvas.Canvas.save(self)

    def _draw_page_footer(self, page_count):
        self.saveState()
        self.setFont("Helvetica", 7)
        self.setFillColor(colors.HexColor("#555555"))

        # Left — print timestamp
        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.drawString(MARGIN_LEFT, 8 * mm, f"Printed: {ts}")

        # Right — page N of M
        page_text = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(
            self._pagesize[0] - MARGIN_RIGHT, 8 * mm, page_text
        )
        self.restoreState()


# ---------------------------------------------------------------------------
# Shared blocks
# ---------------------------------------------------------------------------

def fmt_decimal(value, decimals=2) -> str:
    """Format a Decimal or float to a string with comma thousands separator."""
    try:
        d = Decimal(str(value))
        if decimals == 0:
            return f"{int(d):,}"
        return f"{d:,.{decimals}f}"
    except Exception:
        return str(value)


def build_header_block(ctx: dict, styles: dict, title: str) -> list:
    """
    Returns a list of Platypus flowables for the terminal / store header block.
    """
    flowables = []

    header_lines = ctx.get("header_lines", [])

    if header_lines:
        # First line = store name (bold, larger)
        flowables.append(Paragraph(header_lines[0], styles["header_store"]))
        for line in header_lines[1:]:
            flowables.append(Paragraph(line, styles["header_line"]))
    else:
        # Fallback if no receipt headers configured
        flowables.append(
            Paragraph(
                f"Store {ctx['store_id']} — Terminal {ctx['terminal_id']}",
                styles["header_store"],
            )
        )

    flowables.append(Spacer(1, 4))
    flowables.append(Paragraph(title, styles["report_title"]))
    flowables.append(
        HRFlowable(width="100%", thickness=1.5, color=COLOR_RULE, spaceAfter=4)
    )
    return flowables


def build_signature_block(styles: dict, page_width: float) -> list:
    """
    Three evenly spaced signature lines: Prepared by / Checked by / Approved by.
    """
    usable    = page_width - MARGIN_LEFT - MARGIN_RIGHT
    col_width = usable / 3

    sig_data = [[
        Paragraph("_" * 28, styles["sig_label"]),
        Paragraph("_" * 28, styles["sig_label"]),
        Paragraph("_" * 28, styles["sig_label"]),
    ], [
        Paragraph("Prepared by",  styles["sig_label"]),
        Paragraph("Checked by",   styles["sig_label"]),
        Paragraph("Approved by",  styles["sig_label"]),
    ]]

    sig_table = Table(sig_data, colWidths=[col_width, col_width, col_width])
    sig_table.setStyle(TableStyle([
        ("ALIGN",   (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",  (0, 0), (-1, -1), "BOTTOM"),
        ("TOPPADDING",    (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))

    return [Spacer(1, 24), sig_table]


def build_no_data_block(styles: dict, message: str) -> list:
    """Shown when there is nothing to list."""
    return [
        Spacer(1, 20),
        Paragraph(
            message,
            ParagraphStyle(
                "no_data",
                fontName="Helvetica-Oblique",
                fontSize=9,
                alignment=TA_CENTER,
                textColor=colors.grey,
            ),
        ),
    ]


def build_pdf(story: list, page_size) -> bytes:
    """Lay the flowables out on pages with the shared margins and page footer."""
    page_width, page_height = page_size
    buffer = io.BytesIO()
    doc = BaseDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=MARGIN_LEFT,
        rightMargin=MARGIN_RIGHT,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
    )

    frame = Frame(
        MARGIN_LEFT,
        MARGIN_BOTTOM,
        page_width  - MARGIN_LEFT - MARGIN_RIGHT,
        page_height - MARGIN_TOP  - MARGIN_BOTTOM,
        id="main",
    )
    doc.addPageTemplates([PageTemplate(id="main", frames=frame)])

    # -- Build PDF using numbered canvas --
    doc.build(story, canvasmaker=_NumberedCanvas)

    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
