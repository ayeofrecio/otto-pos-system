"""
Transaction archive: keeps a file copy of receipts, voids and Z-Readings.

    <TRANSACTION_ARCHIVE_DIR>/<business year>/<store>-<terminal>_<ref>_<KIND>_<time>.txt

The .txt file is for reading. Receipts and Z-Readings also get a .prn file
holding the exact printer bytes, which is what a reprint sends to the printer.
Each reprint is also saved as a REPRINT .txt, showing what was printed.

Settings (see config/settings/base.py): TRANSACTION_ARCHIVE_ENABLED and
TRANSACTION_ARCHIVE_DIR.
"""
import datetime
import re
from pathlib import Path

from django.conf import settings

from auditlog.api import log_exception
from auditlog.constants import Code, Kind

SALE = "SALE"
REFUND = "REFUND"
REPRINT = "REPRINT"
VOID_TRANSACTION = "VOIDTRANS"
VOID_PREVIOUS = "VOIDPREV"
Z_READING = "ZREAD"
Z_READING_UNPRINTED = "ZREAD_UNPRINTED"

_INIT = b"\x1b\x40"           # ESC @   reset printer
_ALIGN_LEFT = b"\x1b\x61\x00"
_ALIGN_CENTER = b"\x1b\x61\x01"

# Every printer command used by the receipt and Z-Reading printouts.
_COMMANDS = re.compile(
    rb"\x1b\x40"              # reset
    rb"|\x1b\x61(.)"          # alignment (group 1 = mode)
    rb"|\x1b[\x21\x45]."      # text size, bold
    rb"|\x1b\x70..."          # cash drawer pulse
    rb"|\x1d\x56.",           # paper cut
    re.DOTALL,
)


class BufferPrinter:
    """A printer that only collects bytes. Same .write()/.close() as a real one."""

    def __init__(self):
        self.data = b""

    def write(self, data: bytes):
        self.data += data

    def close(self):
        pass


def escpos_to_text(data: bytes, width: int) -> str:
    """Turn printer bytes into plain text, keeping centered lines centered."""
    centered = False
    lines = []
    for raw_line in data.split(b"\n"):
        for command in _COMMANDS.finditer(raw_line):
            if command.group() == _INIT:
                centered = False
            elif command.group(1) is not None:
                centered = command.group(1) in (b"\x01", b"1")
        text = _COMMANDS.sub(b"", raw_line).decode("utf-8", errors="replace")
        if centered:
            text = text.strip().center(width)
        lines.append(text.rstrip())
    return "\n".join(lines).rstrip() + "\n"


def save_document(text, raw=None, *, business_date, store_id, terminal_id, ref, kind) -> Path:
    """
    Write one document into its year folder and return the .txt path.
    Existing files are never overwritten: a clash gets _2, _3, ...
    """
    folder = Path(settings.TRANSACTION_ARCHIVE_DIR) / str(business_date.year)
    folder.mkdir(parents=True, exist_ok=True)

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{store_id}-{terminal_id}_{ref}_{kind}_{stamp}"

    for attempt in range(1, 100):
        name = base if attempt == 1 else f"{base}_{attempt}"
        text_path = folder / f"{name}.txt"
        try:
            with open(text_path, "x", encoding="utf-8") as handle:
                handle.write(text)
        except FileExistsError:
            continue
        if raw is not None:
            with open(folder / f"{name}.prn", "xb") as handle:
                handle.write(raw)
        return text_path

    raise FileExistsError(f"Could not find a free file name for {base}")


def archive_document(kind, ref, *, business_date, store_id, terminal_id, build):
    """
    Safe wrapper used by the POS views. `build()` returns (text, raw_bytes_or_None).

    Never raises: a full disk or missing drive must not block a sale or a
    session close. Failures are written to the exception log.
    """
    if not settings.TRANSACTION_ARCHIVE_ENABLED:
        return None
    try:
        text, raw = build()
        return save_document(
            text, raw, business_date=business_date, store_id=store_id,
            terminal_id=terminal_id, ref=ref, kind=kind,
        )
    except Exception as e:
        log_exception(Kind.DATA, Code.ARCHIVE_FAILED, f"Could not save {kind} {ref}: {e}",
                      exc=e, entity="archive", entity_id=ref, transaction_no=ref)
        return None


def build_void_slip(*, title, header_lines, transaction_no, cashier, approver,
                    items, total, width) -> str:
    """Plain-text record of a voided transaction."""

    def left_right(left, right):
        return f"{left}".ljust(width - len(right)) + right

    separator = "-" * width
    lines = [line.center(width).rstrip() for line in header_lines]
    lines += [
        "",
        title.center(width).rstrip(),
        "",
        f"SI #       : {transaction_no}",
        f"Date       : {datetime.datetime.now():%m/%d/%Y %I:%M:%S %p}",
        f"Cashier    : {cashier}",
        f"Approved by: {approver}",
        separator,
    ]
    for item in items:
        lines.append((item.item_description or "")[:width])
        lines.append(left_right(
            f" {float(item.item_qty or 0):,.0f} X {float(item.item_price or 0):,.2f}",
            f"{float(item.item_price_ext or 0):,.2f}",
        ))
    lines += [separator, left_right("VOIDED TOTAL", f"{float(total or 0):,.2f}")]
    return "\n".join(lines) + "\n"


def find_receipt(store_id, terminal_id, transaction_no):
    """Newest saved sale/refund .prn for this receipt number, or None."""
    root = Path(settings.TRANSACTION_ARCHIVE_DIR)
    matches = []
    for path in root.glob(f"*/{store_id}-{terminal_id}_{transaction_no}_*.prn"):
        _, _, kind, saved_at = path.stem.split("_", 3)
        if kind in (SALE, REFUND):
            matches.append((saved_at, path))
    return max(matches)[1] if matches else None


_Z_NAME = re.compile(
    r"(?P<store>[^-_]+)-(?P<terminal>[^_]+)_S(?P<session>\d+)"
    r"_(?P<kind>ZREAD(?:_UNPRINTED)?)_(?P<saved>\d{8}_\d{6})(?:_\d+)?"
)


def list_z_readings():
    """(.prn path, name parts) for every saved Z-Reading."""
    for path in Path(settings.TRANSACTION_ARCHIVE_DIR).glob("*/*_ZREAD*.prn"):
        match = _Z_NAME.fullmatch(path.stem)
        if match:
            yield path, match.groupdict()


def _centered_block(banner_lines) -> bytes:
    text = "".join(f"{line}\n" for line in banner_lines).encode("utf-8")
    return _ALIGN_CENTER + text + _ALIGN_LEFT


def add_reprint_banner(raw: bytes, banner_lines) -> bytes:
    """Put centered lines at the top of a saved printout."""
    banner = _centered_block(banner_lines)
    if raw.startswith(_INIT):  # keep the reset command first
        return _INIT + banner + raw[len(_INIT):]
    return banner + raw


def add_middle_banner(raw: bytes, banner_lines) -> bytes:
    """
    Put centered lines in the middle of a saved printout: right after the
    "-----" divider closest to the middle (on a receipt, between the items and
    the totals), so no item is split in two.
    """
    lines = raw.split(b"\n")
    texts = [_COMMANDS.sub(b"", line).strip() for line in lines]
    last_text = max((i for i, text in enumerate(texts) if text), default=0)
    middle = last_text // 2
    dividers = [i for i, text in enumerate(texts) if text and not text.strip(b"-")]
    after = min(dividers, key=lambda i: abs(i - middle)) if dividers else middle

    head = b"".join(line + b"\n" for line in lines[:after + 1])
    return head + _centered_block(banner_lines) + b"\n".join(lines[after + 1:])
