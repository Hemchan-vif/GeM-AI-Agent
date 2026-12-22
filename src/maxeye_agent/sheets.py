"""Google Sheets sink using the strict 7-column GeM tender schema."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests

from maxeye_agent.excel_store import EXCEL_COLUMNS, ExcelSyncResult, _format_dt, _normalize_date_cell
from maxeye_agent.models import TenderRecord

logger = logging.getLogger(__name__)


class GoogleSheetsSink:
    """Incremental, duplicate-safe online Google Sheets sync matching Excel rules."""

    def __init__(
        self,
        spreadsheet_id: str,
        service_account_json: str,
        worksheet_name: str = "Bids",
        timezone: str = "Asia/Kolkata",
    ):
        try:
            import gspread
            from google.oauth2.service_account import Credentials
        except ImportError as exc:
            raise RuntimeError("Install Google Sheets support: pip install -e '.[sheets]'") from exc
        try:
            credentials_info = json.loads(service_account_json)
        except json.JSONDecodeError as exc:
            raise ValueError("GOOGLE_SERVICE_ACCOUNT_JSON must contain valid service-account JSON") from exc

        credentials = Credentials.from_service_account_info(
            credentials_info,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        self.client = gspread.authorize(credentials)
        self.spreadsheet = self.client.open_by_key(spreadsheet_id)
        self.worksheet_name = worksheet_name
        self.timezone = timezone
        self.worksheet = self._get_or_create_worksheet()

    def _get_or_create_worksheet(self):
        import gspread

        try:
            return self.spreadsheet.worksheet(self.worksheet_name)
        except gspread.WorksheetNotFound:
            return self.spreadsheet.add_worksheet(title=self.worksheet_name, rows=1000, cols=len(EXCEL_COLUMNS))

    def upsert_tenders(
        self,
        records: list[TenderRecord],
        *,
        run_date: date | None = None,
    ) -> ExcelSyncResult:
        """Upsert matched tenders into the Google Sheet using the exact 7-column rules."""
        today_str = (run_date or datetime.now(ZoneInfo(self.timezone)).date()).isoformat()
        values = self.worksheet.get_all_values()

        if not values or not any(values[0]):
            self.worksheet.update(range_name="A1", values=[EXCEL_COLUMNS], value_input_option="RAW")
            self.worksheet.freeze(rows=1)
            values = [EXCEL_COLUMNS]
        elif [c.strip() for c in values[0][: len(EXCEL_COLUMNS)]] != EXCEL_COLUMNS:
            raise ValueError(
                f"Google Sheet tab '{self.worksheet_name}' headers {values[0]} do not match {EXCEL_COLUMNS}"
            )

        existing_by_bid_id: dict[str, int] = {}
        date_groups: dict[str, list[int]] = {}
        last_non_empty_row = 1

        for idx, row in enumerate(values[1:], start=2):
            padded = row + [""] * (len(EXCEL_COLUMNS) - len(row))
            if all(not str(v).strip() for v in padded[: len(EXCEL_COLUMNS)]):
                continue
            last_non_empty_row = idx
            row_date = _normalize_date_cell(padded[0])
            bid_id = str(padded[2]).strip().upper()
            if bid_id:
                existing_by_bid_id[bid_id] = idx
            if row_date:
                date_groups.setdefault(row_date, []).append(idx)

        result = ExcelSyncResult()
        updates: list[dict] = []
        new_records: list[TenderRecord] = []

        for rec in records:
            bid_id = rec.source_tender_id.strip().upper()
            new_title = rec.title.strip()
            new_dept = (rec.department or "").strip()
            new_open = _format_dt(rec.published_at, rec.status, self.timezone)
            new_close = _format_dt(rec.deadline_at, None, self.timezone)

            if bid_id in existing_by_bid_id:
                row_idx = existing_by_bid_id[bid_id]
                old_row = values[row_idx - 1]
                padded = old_row + [""] * (len(EXCEL_COLUMNS) - len(old_row))
                if (
                    str(padded[3]).strip(),
                    str(padded[4]).strip(),
                    str(padded[5]).strip(),
                    str(padded[6]).strip(),
                ) != (new_title, new_dept, new_open, new_close):
                    updates.append(
                        {
                            "range": f"D{row_idx}:G{row_idx}",
                            "values": [[new_title, new_dept, new_open, new_close]],
                        }
                    )
                    result.updated += 1
                else:
                    result.unchanged += 1
            else:
                new_records.append(rec)
                existing_by_bid_id[bid_id] = -1

        if updates:
            self.worksheet.batch_update(updates, value_input_option="RAW")

        if new_records:
            rows_to_append: list[list[str | int]] = []
            if today_str in date_groups:
                group_rows = date_groups[today_str]
                existing_snos = [
                    int(values[r - 1][1])
                    for r in group_rows
                    if len(values[r - 1]) > 1 and str(values[r - 1][1]).strip().isdigit()
                ]
                next_sno = (max(existing_snos) + 1) if existing_snos else (len(group_rows) + 1)
            else:
                next_sno = 1
                if last_non_empty_row > 1:
                    rows_to_append.append([""] * len(EXCEL_COLUMNS))

            for offset, rec in enumerate(new_records):
                rows_to_append.append(
                    [
                        today_str,
                        next_sno + offset,
                        rec.source_tender_id.strip().upper(),
                        rec.title.strip(),
                        (rec.department or "").strip(),
                        _format_dt(rec.published_at, rec.status, self.timezone),
                        _format_dt(rec.deadline_at, None, self.timezone),
                    ]
                )
            self.worksheet.append_rows(rows_to_append, value_input_option="RAW")
            result.inserted = len(new_records)

        result.total_records = len([k for k in existing_by_bid_id if existing_by_bid_id[k] > 0]) + result.inserted
        logger.info(
            "Google Sheets sync complete: inserted=%d updated=%d total=%d",
            result.inserted,
            result.updated,
            result.total_records,
        )
        return result


class GoogleAppsScriptSink:
    """Push matched tenders to a Google Sheet via a user-deployed Apps Script Web App URL (no service account)."""

    def __init__(self, webhook_url: str, worksheet_name: str = "Bids", timezone: str = "Asia/Kolkata"):
        self.webhook_url = webhook_url.strip()
        self.worksheet_name = worksheet_name
        self.timezone = timezone

    def upsert_tenders(
        self,
        records: list[TenderRecord],
        *,
        run_date: date | None = None,
    ) -> ExcelSyncResult:
        today_str = (run_date or datetime.now(ZoneInfo(self.timezone)).date()).isoformat()
        payload = {
            "worksheet_name": self.worksheet_name,
            "today_date": today_str,
            "records": [
                {
                    "gem_bid_id": rec.source_tender_id.strip().upper(),
                    "title": rec.title.strip(),
                    "dept_name": (rec.department or "").strip(),
                    "open_date": _format_dt(rec.published_at, rec.status, self.timezone),
                    "close_date": _format_dt(rec.deadline_at, None, self.timezone),
                }
                for rec in records
            ],
        }
        resp = requests.post(self.webhook_url, json=payload, timeout=45)
        resp.raise_for_status()
        data = resp.json()
        return ExcelSyncResult(
            inserted=int(data.get("inserted", 0)),
            updated=int(data.get("updated", 0)),
            unchanged=int(data.get("unchanged", 0)),
            total_records=int(data.get("total_records", 0)),
        )
