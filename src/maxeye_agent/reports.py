import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path


HEADERS = [
    "S.No", "Record ID", "Tender / Bid ID", "Tender Title", "Source Portal",
    "Issuing Authority", "Department / Buyer", "State", "City / Delivery Location",
    "Matched MaxEye Product / Service", "AI Match Status", "Match Score (0-100)", "Priority",
    "Estimated Tender Value (INR)", "EMD (INR)", "Published Date", "Submission Deadline",
    "Bid Document URL", "Original Tender URL", "Corrigendum / Amendment URL",
]


def _load_rows(db_path: Path) -> tuple[list[dict], list[dict]]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        opportunities = [dict(row) for row in conn.execute("SELECT * FROM opportunities ORDER BY deadline_at")]
        runs = [dict(row) for row in conn.execute("SELECT * FROM collection_runs ORDER BY started_at DESC")]
    return opportunities, runs


def generate_workbook(db_path: Path, output_dir: Path, now: datetime | None = None) -> Path:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise RuntimeError("Install Excel support: py -m pip install -e .[excel]") from exc
    now = now or datetime.now(UTC)
    opportunities, runs = _load_rows(db_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"MaxEye_Tender_Report_{now.date().isoformat()}.xlsx"
    wb = Workbook()
    dash = wb.active
    dash.title = "Opportunity Dashboard"
    high = [o for o in opportunities if (o.get("score") or 0) >= 70]
    upcoming = []
    for item in opportunities:
        try:
            deadline = datetime.fromisoformat((item.get("deadline_at") or "").replace("Z", "+00:00"))
            if now <= deadline <= now + timedelta(days=14):
                upcoming.append(item)
        except ValueError:
            pass
    dash.append(["Metric", "Value"])
    for row in [
        ("Report generated (UTC)", now.isoformat()),
        ("Total opportunities", len(opportunities)),
        ("High priority (score ≥ 70)", len(high)),
        ("Upcoming deadlines (14 days)", len(upcoming)),
        ("Latest collection run", runs[0].get("started_at", "") if runs else ""),
    ]:
        dash.append(list(row))

    def append_opps(sheet, records):
        sheet.append(HEADERS)
        for serial, op in enumerate(records, start=1):
            matched = ", ".join(json.loads(op.get("matched_products_json") or "[]"))
            score = op.get("score") or 0
            priority = "High" if score >= 70 else "Medium" if score >= 40 else "Low"
            sheet.append([
                serial, op["id"], op["source_tender_id"], op["title"], op["source"],
                None, op["department"], None, op["location"], matched, op.get("ai_match_status", "pending"), score, priority,
                op["estimated_value"], op["emd"], op["published_at"], op["deadline_at"],
                None, op["canonical_url"], None,
            ])
            cell = sheet.cell(sheet.max_row, 19)
            cell.hyperlink = op["canonical_url"]
            cell.style = "Hyperlink"

    all_sheet = wb.create_sheet("All Opportunities")
    append_opps(all_sheet, opportunities)
    high_sheet = wb.create_sheet("High Priority")
    append_opps(high_sheet, high)
    deadline_sheet = wb.create_sheet("Deadline Tracker")
    append_opps(deadline_sheet, upcoming)
    history = wb.create_sheet("Search History")
    history.append(["Run ID", "Started", "Finished", "Action", "Status", "New", "Modified", "Sources", "Errors"])
    for run in runs:
        history.append([run["id"], run["started_at"], run["finished_at"], run["action"], run["status"],
                        run["discovered_count"], run["modified_count"], run["sources_json"], run["error_summary"]])

    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions if sheet.max_row > 1 else "A1"
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="17365D")
        for col in sheet.columns:
            width = min(55, max(12, max((len(str(c.value or "")) for c in col), default=12) + 2))
            sheet.column_dimensions[get_column_letter(col[0].column)].width = width
    wb.save(path)
    return path
