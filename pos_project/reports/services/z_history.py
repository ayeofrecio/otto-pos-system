"""Z-Readings saved at day close (see sales/archive.py). The files are never changed."""
import datetime
from dataclasses import dataclass
from pathlib import Path

from sales import archive
from users.models import POSSession

from . import common


@dataclass
class ZEntry:
    name: str                        # file name without extension; used in URLs
    session_id: int
    store_id: str
    terminal_id: str
    business_date: datetime.date
    saved_at: datetime.datetime
    printed: bool
    raw_path: Path                   # printer bytes (.prn)

    def text(self) -> str:
        return self.raw_path.with_suffix(".txt").read_text(encoding="utf-8")


def list_entries(filters) -> list:
    """Saved Z-Readings for sessions in the date range, newest first."""
    sessions = {
        s.pk: s for s in common.for_terminal(POSSession.objects, filters).filter(
            business_date__range=(filters.date_from, filters.date_to)
        )
    }
    entries = []
    for path, parts in archive.list_z_readings():
        session = sessions.get(int(parts["session"]))
        if (session is None or session.terminal_id != parts["terminal"]
                or session.store_id != parts["store"]):
            continue
        entries.append(ZEntry(
            name=path.stem, session_id=session.pk, store_id=session.store_id,
            terminal_id=session.terminal_id, business_date=session.business_date,
            saved_at=datetime.datetime.strptime(parts["saved"], "%Y%m%d_%H%M%S"),
            printed=parts["kind"] == archive.Z_READING, raw_path=path,
        ))
    return sorted(entries, key=lambda e: (e.business_date, e.saved_at), reverse=True)


def find_entry(name, store_id):
    """Look a name up among the listed files (so a URL can never reach other paths)."""
    everything = common.Filters(store_id, "", datetime.date.min, datetime.date.max)
    return next((e for e in list_entries(everything) if e.name == name), None)
