"""CLI entry point and orchestrated GeM tender monitoring workflow."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from maxeye_agent.collectors.gem import GeMCollector
from maxeye_agent.config import Settings
from maxeye_agent.database import Database
from maxeye_agent.excel_store import ExcelSyncResult, ExcelTenderStore, workbook_file_lock
from maxeye_agent.knowledge import load_keywords
from maxeye_agent.matching import HybridKeywordMatcher
from maxeye_agent.sheets import GoogleAppsScriptSink, GoogleSheetsSink
from maxeye_agent.temp_store import TempCollectionStore

logger = logging.getLogger(__name__)


def _find_project_root() -> Path:
    """Find checkout data when this module was installed into site-packages."""
    candidates = (Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[2])
    for candidate in candidates:
        if (candidate / "knowledge" / "search_keywords.yml").is_file() and (
            candidate / "schema" / "sqlite.sql"
        ).is_file():
            return candidate
    raise RuntimeError(
        "Could not find the project knowledge/ and schema/ directories. "
        "Run the agent from the checked-out project directory."
    )


ROOT = _find_project_root()


def _resolve_path(raw: str) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else ROOT / p


def _configure_logging(settings: Settings) -> Path:
    log_dir = _resolve_path(settings.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "gem_monitor.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")

    # Avoid duplicate handlers if invoked repeatedly in tests
    if not root_logger.handlers:
        stream_h = logging.StreamHandler(sys.stdout)
        stream_h.setFormatter(fmt)
        root_logger.addHandler(stream_h)

        file_h = logging.FileHandler(log_file, encoding="utf-8")
        file_h.setFormatter(fmt)
        root_logger.addHandler(file_h)

    return log_file


def run_monitoring(
    settings: Settings,
    *,
    action: str = "monitor",
    resume: bool | None = None,
) -> tuple[int, dict]:
    """Execute the full GeM monitoring pipeline and return (exit_code, summary_dict)."""
    tz = ZoneInfo(settings.timezone)
    start_dt = datetime.now(tz)
    logger.info("Starting GeM monitoring run_id_pending url=%s max_pages=%d", settings.effective_gem_search_url, settings.gem_max_pages)

    db = Database(_resolve_path(settings.sqlite_path.as_posix()))
    db.initialize(ROOT / "schema" / "sqlite.sql")
    run_id = db.start_run(action)

    keywords_file = _resolve_path(settings.keywords_path)
    keywords = load_keywords(keywords_file)

    temp_store = TempCollectionStore(
        db_path=_resolve_path(settings.gem_temp_db_path),
        checkpoint_path=_resolve_path(settings.gem_checkpoint_path),
        timezone=settings.timezone,
    )
    collector = GeMCollector(settings, temp_store=temp_store)
    matcher = HybridKeywordMatcher(
        keywords,
        fuzzy_threshold=settings.fuzzy_match_threshold,
        semantic_enabled=settings.semantic_match_enabled,
        semantic_model_name=settings.semantic_model_name,
        semantic_threshold=settings.semantic_similarity_threshold,
        semantic_batch_size=settings.semantic_batch_size,
        matching_config_path=ROOT / "config" / "matching_config.json",
        keyword_groups_path=ROOT / "config" / "maxeye_keywords.json",
    )
    excel_store = ExcelTenderStore(
        workbook_path=_resolve_path(settings.excel_workbook_path),
        worksheet_name=settings.excel_worksheet_name,
        timezone=settings.timezone,
    )

    errors: list[str] = []
    excel_result = ExcelSyncResult()
    sheets_result = ExcelSyncResult()
    matched_records = []
    match_debug: list[dict] = []
    execution_status = "failed"

    log_dir = _resolve_path(settings.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    temp_log_path = log_dir / "temp_collected_tenders.jsonl"
    analysis_log_path = log_dir / "ai_match_analysis.jsonl"

    run_lock_path = temp_store.db_path.parent / "monitor_run.lock"
    try:
        with workbook_file_lock(run_lock_path, timeout_seconds=5.0):
            # Stage 1: Collect from GeM into temporary store + temporary log
            records = []
            try:
                records = collector.collect(keywords, run_id=run_id, resume=resume)
            except Exception as cexc:
                logger.exception("GeM collector raised exception (%s); recovering saved temp records", type(cexc).__name__)
                errors.append(f"collector: {type(cexc).__name__}: {cexc}")
                records = temp_store.get_all_records()
                if collector.metrics.status == "not_started":
                    collector.metrics.status = "partial" if records else "failed"
            errors.extend(collector.metrics.error_details)

            with temp_log_path.open("w", encoding="utf-8") as tf:
                for rec in records:
                    tf.write(
                        json.dumps(
                            {
                                "gem_bid_id": rec.source_tender_id,
                                "title": rec.title,
                                "dept_name": rec.department or "",
                                "open_date": rec.published_at.isoformat() if rec.published_at else (rec.status or ""),
                                "close_date": rec.deadline_at.isoformat() if rec.deadline_at else "",
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )

            # Stage 2: AI & keyword analysis on the temporary log records
            if records:
                titles = [r.title for r in records]
                match_results = matcher.match_titles(titles)
                with analysis_log_path.open("w", encoding="utf-8") as af:
                    for rec, mres in zip(records, match_results):
                        af.write(
                            json.dumps(
                                {
                                    "gem_bid_id": rec.source_tender_id,
                                    "title": rec.title,
                                    "is_match": mres.is_match,
                                    "classification": mres.classification,
                                    "match_level": mres.match_level,
                                    "matched_keyword": mres.matched_keyword,
                                    "matched_group": mres.matched_group,
                                    "score": mres.score,
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                        if mres.is_match:
                            matched_records.append(rec)
                            match_debug.append(
                                {
                                    "bid_id": rec.source_tender_id,
                                    "level": mres.match_level,
                                    "keyword": mres.matched_keyword,
                                    "score": mres.score,
                                }
                            )

            # Stage 3: Move ONLY matched tenders to Excel workbook & optional Google Sheet
            if matched_records:
                excel_result = excel_store.upsert_tenders(matched_records, run_date=start_dt.date())
                if settings.google_apps_script_url:
                    try:
                        wsink = GoogleAppsScriptSink(
                            settings.google_apps_script_url,
                            settings.excel_worksheet_name,
                            timezone=settings.timezone,
                        )
                        sheets_result = wsink.upsert_tenders(matched_records, run_date=start_dt.date())
                    except Exception as gexc:
                        logger.warning("Google Apps Script sync failed (%s): %s", type(gexc).__name__, gexc)
                        errors.append(f"google_apps_script: {type(gexc).__name__}: {gexc}")
                elif settings.google_sheet_id and settings.google_service_account_json:
                    try:
                        gsink = GoogleSheetsSink(
                            settings.google_sheet_id,
                            settings.google_service_account_json,
                            settings.google_sheet_tab,
                            timezone=settings.timezone,
                        )
                        sheets_result = gsink.upsert_tenders(matched_records, run_date=start_dt.date())
                    except Exception as gexc:
                        logger.warning("Online Google Sheet sync failed (%s): %s", type(gexc).__name__, gexc)
                        errors.append(f"google_sheets: {type(gexc).__name__}: {gexc}")
            elif excel_store.workbook_path.is_file():
                # Read current count without modifying workbook
                excel_result = excel_store.upsert_tenders([], run_date=start_dt.date())

            execution_status = collector.metrics.status
            if execution_status == "completed":
                # Avoid permanent storage of unmatched records after successful run
                temp_store.clear()
    except Exception as exc:
        logger.exception("Monitoring run %s failed: %s", run_id, exc)
        errors.append(f"{type(exc).__name__}: {exc}")
        execution_status = "failed"

    end_dt = datetime.now(tz)
    summary = {
        "run_id": run_id,
        "action": action,
        "timezone": settings.timezone,
        "start_time": start_dt.isoformat(),
        "completion_time": end_dt.isoformat(),
        "total_pages_discovered": collector.metrics.total_pages_discovered,
        "pages_successfully_processed": collector.metrics.pages_processed,
        "pages_failed": collector.metrics.pages_failed,
        "total_tender_titles_collected": collector.metrics.total_titles_collected,
        "unique_tender_titles_collected": collector.metrics.unique_records,
        "duplicate_records_detected": collector.metrics.duplicates_detected,
        "total_relevant_matches": len(matched_records),
        "new_bid_ids_inserted": excel_result.inserted,
        "existing_bid_ids_updated": excel_result.updated,
        "total_records_in_excel": excel_result.total_records,
        "execution_status": execution_status,
        "error_details": errors,
        "matched_debug_sample": match_debug[:25],
    }

    db.finish_run(
        run_id,
        status=execution_status,
        sources={"gem": summary},
        discovered=excel_result.inserted,
        modified=excel_result.updated,
        error_summary="; ".join(errors) or None,
    )

    log_dir = _resolve_path(settings.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    summary_path = log_dir / "latest_run_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    logger.info("EXECUTION SUMMARY: %s", json.dumps(summary, ensure_ascii=False))

    exit_code = 0 if execution_status in {"completed", "disabled"} else 1
    return exit_code, summary


def main() -> int:
    parser = argparse.ArgumentParser(description="MaxEye GeM BidPlus tender monitoring agent")
    parser.add_argument(
        "--action",
        choices=["monitor", "collect", "fresh-monitor"],
        default="monitor",
        help="Run automated GeM monitoring (resumes interrupted runs unless fresh-monitor is used)",
    )
    args = parser.parse_args()
    settings = Settings()
    _configure_logging(settings)

    resume = False if args.action == "fresh-monitor" else None
    exit_code, _ = run_monitoring(settings, action=args.action, resume=resume)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
