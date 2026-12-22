from datetime import date, datetime
from zoneinfo import ZoneInfo

from openpyxl import Workbook, load_workbook

from maxeye_agent.excel_store import EXCEL_COLUMNS, ExcelTenderStore
from maxeye_agent.models import TenderRecord

IST = ZoneInfo("Asia/Kolkata")


def _make_record(bid_id: str, title: str, dept: str = "DRDO") -> TenderRecord:
    return TenderRecord(
        source="gem",
        source_tender_id=bid_id,
        canonical_url=f"https://bidplus.gem.gov.in/showbidDocument/{bid_id.split('/')[-1]}",
        title=title,
        department=dept,
        published_at=datetime(2026, 12, 10, 10, 0, tzinfo=IST),
        deadline_at=datetime(2026, 12, 25, 15, 0, tzinfo=IST),
    )


def test_excel_insert_dedup_update_and_date_grouping(tmp_path):
    wb_path = tmp_path / "tenders.xlsx"
    # Pre-create workbook with an unrelated sheet to verify preservation
    wb = Workbook()
    ws_other = wb.active
    ws_other.title = "Notes"
    ws_other["A1"] = "Keep me"
    wb.save(wb_path)

    store = ExcelTenderStore(wb_path, worksheet_name="Bids")
    day1 = date(2026, 12, 20)
    day2 = date(2026, 12, 21)

    # Scenario 1: New relevant Bid ID is inserted
    res1 = store.upsert_tenders([_make_record("GEM/2026/B/1001", "GNSS Simulator")], run_date=day1)
    assert res1.inserted == 1
    assert res1.updated == 0
    assert res1.total_records == 1

    # Scenario 2 & 4: Same day second run -> no duplicate, no extra blank row, sequential S.No
    res2 = store.upsert_tenders(
        [
            _make_record("GEM/2026/B/1001", "GNSS Simulator"),
            _make_record("GEM/2026/B/1002", "Battery Cell Simulator"),
        ],
        run_date=day1,
    )
    assert res2.inserted == 1
    assert res2.unchanged == 1
    assert res2.total_records == 2

    # Scenario 3, 5, 6: New date -> 1 blank row, old Bid ID updated in place (keeps day1 & S.No=1),
    # new Bid ID inserted under day2 with S.No=1
    res3 = store.upsert_tenders(
        [
            _make_record("GEM/2026/B/1001", "GNSS Simulator Updated Title", dept="ISRO"),
            _make_record("GEM/2026/B/1003", "EV Charging Simulator"),
        ],
        run_date=day2,
    )
    assert res3.updated == 1
    assert res3.inserted == 1
    assert res3.total_records == 3

    loaded = load_workbook(wb_path)
    assert "Notes" in loaded.sheetnames
    assert loaded["Notes"]["A1"].value == "Keep me"

    ws = loaded["Bids"]
    rows = [[ws.cell(r, c).value for c in range(1, 8)] for r in range(1, ws.max_row + 1)]
    assert rows[0] == EXCEL_COLUMNS
    # Row 2: newest date (day2) at the TOP, S.No 1
    assert rows[1][:4] == ["2026-12-21", 1, "GEM/2026/B/1003", "EV Charging Simulator"]
    # Row 3: exactly one completely blank row separating day2 (above) from day1 (below)
    assert all(v is None for v in rows[2])
    # Row 4: day1, S.No 1, updated title & dept, preserved discovery date day1
    assert rows[3][:5] == ["2026-12-20", 1, "GEM/2026/B/1001", "GNSS Simulator Updated Title", "ISRO"]
    # Row 5: day1, S.No 2
    assert rows[4][:4] == ["2026-12-20", 2, "GEM/2026/B/1002", "Battery Cell Simulator"]
    assert len(rows) == 5
