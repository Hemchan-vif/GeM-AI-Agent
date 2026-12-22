"""Strict incremental Excel workbook persistence for matched GeM tenders."""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from maxeye_agent.models import TenderRecord

logger = logging.getLogger(__name__)

EXCEL_COLUMNS = [
    "Today Date",
    "S.No",
    "GeM Bid ID",
    "Bid Title",
    "Dept Name",
    "Open Date",
    "Close Date",
]

DEFAULT_WIDTHS = {
    1: 14,  # Today Date
    2: 8,   # S.No
    3: 24,  # GeM Bid ID
    4: 52,  # Bid Title
    5: 40,  # Dept Name
    6: 22,  # Open Date
    7: 22,  # Close Date
}


@dataclass
class ExcelSyncResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    total_records: int = 0


def _format_dt(dt: datetime | None, fallback: str | None = None, timezone: str = "Asia/Kolkata") -> str:
    if dt is not None:
        local_dt = dt.astimezone(ZoneInfo(timezone)) if dt.tzinfo else dt
        return local_dt.strftime("%d-%m-%Y %I:%M %p")
    return (fallback or "").strip()


def _normalize_date_cell(val) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    return str(val).strip()


class WorkbookLockError(RuntimeError):
    """Raised when the Excel workbook lock cannot be acquired."""


@contextmanager
def workbook_file_lock(workbook_path: Path, timeout_seconds: float = 30.0):
    """Exclusive file-based lock to prevent simultaneous workbook writes."""
    lock_path = workbook_path.with_suffix(workbook_path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_seconds
    fd = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"pid={os.getpid()}\n".encode("ascii"))
            os.close(fd)
            fd = None
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise WorkbookLockError(f"Timed out waiting for workbook lock: {lock_path}")
            time.sleep(0.25)
    try:
        yield
    finally:
        try:
            if lock_path.exists():
                lock_path.unlink()
        except OSError:
            logger.warning("Could not remove workbook lock file %s", lock_path)


class ExcelTenderStore:
    """Manages incremental, duplicate-safe, date-grouped updates to the configured Excel workbook."""

    def __init__(
        self,
        workbook_path: Path,
        worksheet_name: str = "Bids",
        timezone: str = "Asia/Kolkata",
    ):
        self.workbook_path = workbook_path
        self.worksheet_name = worksheet_name
        self.timezone = timezone

    def upsert_tenders(
        self,
        records: list[TenderRecord],
        *,
        run_date: date | None = None,
    ) -> ExcelSyncResult:
        """Upsert matched tenders into the configured workbook and worksheet safely."""
        today_str = (run_date or datetime.now(ZoneInfo(self.timezone)).date()).isoformat()

        with workbook_file_lock(self.workbook_path):
            if self.workbook_path.is_file():
                wb = load_workbook(self.workbook_path)
                if self.worksheet_name in wb.sheetnames:
                    ws = wb[self.worksheet_name]
                else:
                    ws = wb.create_sheet(title=self.worksheet_name)
                    self._init_sheet_header(ws)
            else:
                self.workbook_path.parent.mkdir(parents=True, exist_ok=True)
                wb = Workbook()
                ws = wb.active
                ws.title = self.worksheet_name
                self._init_sheet_header(ws)

            self._ensure_headers(ws)

            # Index existing rows
            existing_by_bid_id: dict[str, int] = {}
            date_groups: dict[str, list[int]] = {}
            last_non_empty_row = 1

            for row_idx in range(2, ws.max_row + 1):
                row_vals = [ws.cell(row=row_idx, column=col).value for col in range(1, 8)]
                if all(v is None or str(v).strip() == "" for v in row_vals):
                    continue
                last_non_empty_row = row_idx
                row_date = _normalize_date_cell(row_vals[0])
                bid_id = str(row_vals[2] or "").strip().upper()
                if bid_id:
                    existing_by_bid_id[bid_id] = row_idx
                if row_date:
                    date_groups.setdefault(row_date, []).append(row_idx)

            result = ExcelSyncResult()
            new_records: list[TenderRecord] = []

            for rec in records:
                bid_id = rec.source_tender_id.strip().upper()
                new_title = rec.title.strip()
                new_dept = (rec.department or "").strip()
                new_open = _format_dt(rec.published_at, rec.status, self.timezone)
                new_close = _format_dt(rec.deadline_at, None, self.timezone)

                if bid_id in existing_by_bid_id:
                    row_idx = existing_by_bid_id[bid_id]
                    if row_idx < 1:
                        # Already queued for insertion in this same batch
                        continue
                    cur_title = str(ws.cell(row=row_idx, column=4).value or "").strip()
                    cur_dept = str(ws.cell(row=row_idx, column=5).value or "").strip()
                    cur_open = str(ws.cell(row=row_idx, column=6).value or "").strip()
                    cur_close = str(ws.cell(row=row_idx, column=7).value or "").strip()

                    if (cur_title, cur_dept, cur_open, cur_close) != (new_title, new_dept, new_open, new_close):
                        ws.cell(row=row_idx, column=4, value=new_title)
                        ws.cell(row=row_idx, column=5, value=new_dept)
                        ws.cell(row=row_idx, column=6, value=new_open)
                        ws.cell(row=row_idx, column=7, value=new_close)
                        result.updated += 1
                    else:
                        result.unchanged += 1
                else:
                    new_records.append(rec)
                    # Guard against duplicates in input list
                    existing_by_bid_id[bid_id] = -1

            if new_records:
                if today_str in date_groups:
                    # Append inside today's existing date group
                    group_rows = date_groups[today_str]
                    insert_at = max(group_rows) + 1
                    existing_snos = [
                        int(ws.cell(row=r, column=2).value)
                        for r in group_rows
                        if str(ws.cell(row=r, column=2).value or "").isdigit()
                    ]
                    next_sno = (max(existing_snos) + 1) if existing_snos else (len(group_rows) + 1)
                    # Shift rows below insert_at down if another date group follows
                    if insert_at <= last_non_empty_row:
                        ws.insert_rows(insert_at, amount=len(new_records))
                    for offset, rec in enumerate(new_records):
                        self._write_row(
                            ws,
                            row_idx=insert_at + offset,
                            today_str=today_str,
                            sno=next_sno + offset,
                            rec=rec,
                        )
                else:
                    # New date group: insert at the TOP (row 2) above existing older days,
                    # leaving exactly one blank row between today's group and yesterday's group.
                    if last_non_empty_row > 1:
                        ws.insert_rows(2, amount=len(new_records) + 1)
                        # Ensure the separator row is completely blank
                        sep_row = 2 + len(new_records)
                        for col_idx in range(1, len(EXCEL_COLUMNS) + 1):
                            ws.cell(row=sep_row, column=col_idx, value=None)

                    for offset, rec in enumerate(new_records):
                        self._write_row(
                            ws,
                            row_idx=2 + offset,
                            today_str=today_str,
                            sno=offset + 1,
                            rec=rec,
                        )
                result.inserted = len(new_records)

            # Count total valid records in sheet
            total = 0
            for row_idx in range(2, ws.max_row + 1):
                bid_val = ws.cell(row=row_idx, column=3).value
                if bid_val is not None and str(bid_val).strip():
                    total += 1
            result.total_records = total

            # Atomic save via temporary file
            tmp_path = self.workbook_path.with_name(f".{self.workbook_path.stem}.tmp{self.workbook_path.suffix}")
            wb.save(tmp_path)
            os.replace(tmp_path, self.workbook_path)

        return result

    def _write_row(self, ws, *, row_idx: int, today_str: str, sno: int, rec: TenderRecord) -> None:
        values = [
            today_str,
            sno,
            rec.source_tender_id.strip().upper(),
            rec.title.strip(),
            (rec.department or "").strip(),
            _format_dt(rec.published_at, rec.status, self.timezone),
            _format_dt(rec.deadline_at, None, self.timezone),
        ]
        for col_idx, val in enumerate(values, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.alignment = Alignment(vertical="top", wrap_text=(col_idx in {4, 5}))

    @staticmethod
    def _init_sheet_header(ws) -> None:
        ws.append(EXCEL_COLUMNS)
        header_fill = PatternFill("solid", fgColor="17365D")
        header_font = Font(bold=True, color="FFFFFF")
        for col_idx in range(1, len(EXCEL_COLUMNS) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
            ws.column_dimensions[get_column_letter(col_idx)].width = DEFAULT_WIDTHS.get(col_idx, 20)
        ws.freeze_panes = "A2"

    @staticmethod
    def _ensure_headers(ws) -> None:
        if ws.max_row < 1 or all(ws.cell(row=1, column=c).value is None for c in range(1, len(EXCEL_COLUMNS) + 1)):
            ExcelTenderStore._init_sheet_header(ws)
            return
        existing_headers = [str(ws.cell(row=1, column=c).value or "").strip() for c in range(1, len(EXCEL_COLUMNS) + 1)]
        if existing_headers != EXCEL_COLUMNS:
            raise ValueError(
                f"Worksheet '{ws.title}' headers {existing_headers} do not match required columns {EXCEL_COLUMNS}"
            )
