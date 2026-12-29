from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from maxeye_agent.cli import run_monitoring
from maxeye_agent.collectors.gem import GeMCollector
from maxeye_agent.config import Settings
from maxeye_agent.excel_store import ExcelTenderStore
from maxeye_agent.models import TenderRecord
from maxeye_agent.temp_store import CrawlCheckpoint, TempCollectionStore

IST = ZoneInfo("Asia/Kolkata")


def test_temp_store_deduplicates_and_supports_resume(tmp_path):
    store = TempCollectionStore(
        db_path=tmp_path / "temp.db",
        checkpoint_path=tmp_path / "checkpoint.json",
    )
    rec1 = TenderRecord(
        source="gem",
        source_tender_id="GEM/2026/B/2001",
        canonical_url="https://bidplus.gem.gov.in/showbidDocument/2001",
        title="GNSS Simulator",
    )
    ins, dup = store.add_records([rec1, rec1], page_number=1)
    assert ins == 1
    assert dup == 1

    ckpt = CrawlCheckpoint(
        run_id="run-1",
        listing_url="https://bidplus-global.gem.gov.in/",
        total_pages_discovered=5,
        last_completed_page=1,
        pages_processed=1,
        status="partial",
    )
    store.save_checkpoint(ckpt)
    loaded = store.load_checkpoint()
    assert loaded is not None
    assert loaded.last_completed_page == 1
    assert loaded.status == "partial"


def test_failed_crawl_does_not_corrupt_existing_excel(tmp_path, monkeypatch):
    wb_path = tmp_path / "tenders.xlsx"
    excel = ExcelTenderStore(wb_path, worksheet_name="Bids")
    existing = TenderRecord(
        source="gem",
        source_tender_id="GEM/2026/B/3001",
        canonical_url="https://bidplus.gem.gov.in/showbidDocument/3001",
        title="GNSS Simulator",
        published_at=datetime(2026, 12, 10, 10, 0, tzinfo=IST),
        deadline_at=datetime(2026, 12, 25, 15, 0, tzinfo=IST),
    )
    excel.upsert_tenders([existing])

    def broken_collect(self, keywords=None, *, run_id="", resume=None):
        self.metrics.status = "failed"
        self.metrics.pages_failed = 1
        self.metrics.error_details.append("Simulated navigation failure")
        return []

    monkeypatch.setattr("maxeye_agent.collectors.gem.GeMCollector.collect", broken_collect)

    settings = Settings(
        gem_enabled=True,
        semantic_match_enabled=False,
        database_url=f"sqlite:///{(tmp_path / 'agent.db').as_posix()}",
        gem_temp_db_path=str(tmp_path / "temp.db"),
        gem_checkpoint_path=str(tmp_path / "checkpoint.json"),
        excel_workbook_path=str(wb_path),
        excel_worksheet_name="Bids",
        log_dir=str(tmp_path / "logs"),
    )
    exit_code, summary = run_monitoring(settings, action="monitor")
    assert exit_code == 1
    assert summary["execution_status"] == "failed"
    assert summary["total_records_in_excel"] == 1


def test_checkpoint_resumes_only_on_same_day():
    now_ist = datetime.now(IST)
    yesterday_ist = now_ist - timedelta(days=1)
    assert GeMCollector._is_same_day_checkpoint(now_ist.isoformat(), "Asia/Kolkata") is True
    assert GeMCollector._is_same_day_checkpoint(yesterday_ist.isoformat(), "Asia/Kolkata") is False
    assert GeMCollector._is_same_day_checkpoint("", "Asia/Kolkata") is False
