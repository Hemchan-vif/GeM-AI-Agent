"""Isolated temporary data store and page-level checkpointing for GeM collection runs."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from maxeye_agent.models import TenderRecord

logger = logging.getLogger(__name__)


@dataclass
class CrawlCheckpoint:
    run_id: str
    listing_url: str
    total_pages_discovered: int = 0
    last_completed_page: int = 0
    pages_processed: int = 0
    pages_failed: int = 0
    total_collected_raw: int = 0
    duplicates_detected: int = 0
    status: str = "running"
    updated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "listing_url": self.listing_url,
            "total_pages_discovered": self.total_pages_discovered,
            "last_completed_page": self.last_completed_page,
            "pages_processed": self.pages_processed,
            "pages_failed": self.pages_failed,
            "total_collected_raw": self.total_collected_raw,
            "duplicates_detected": self.duplicates_detected,
            "status": self.status,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> CrawlCheckpoint:
        return cls(
            run_id=str(data.get("run_id") or ""),
            listing_url=str(data.get("listing_url") or ""),
            total_pages_discovered=int(data.get("total_pages_discovered") or 0),
            last_completed_page=int(data.get("last_completed_page") or 0),
            pages_processed=int(data.get("pages_processed") or 0),
            pages_failed=int(data.get("pages_failed") or 0),
            total_collected_raw=int(data.get("total_collected_raw") or 0),
            duplicates_detected=int(data.get("duplicates_detected") or 0),
            status=str(data.get("status") or "running"),
            updated_at=str(data.get("updated_at") or ""),
        )


class TempCollectionStore:
    """Temporary SQLite store isolated from Excel persistence.

    Holds extracted tender records during a run, deduplicates by GeM Bid ID,
    records page-level errors, and supports resume from an interrupted run.
    """

    def __init__(self, db_path: Path, checkpoint_path: Path, timezone: str = "Asia/Kolkata"):
        self.db_path = db_path
        self.checkpoint_path = checkpoint_path
        self.tz = ZoneInfo(timezone)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS temp_tenders (
                    gem_bid_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    dept_name TEXT,
                    open_date TEXT,
                    close_date TEXT,
                    canonical_url TEXT NOT NULL,
                    raw_text TEXT,
                    page_number INTEGER,
                    collected_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS page_errors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    page_number INTEGER NOT NULL,
                    error_type TEXT NOT NULL,
                    error_message TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                """
            )

    def _now_iso(self) -> str:
        return datetime.now(self.tz).isoformat()

    def clear(self) -> None:
        """Remove all temporary records and checkpoint state."""
        with self._connect() as conn:
            conn.execute("DELETE FROM temp_tenders")
            conn.execute("DELETE FROM page_errors")
        if self.checkpoint_path.exists():
            self.checkpoint_path.unlink()

    def load_checkpoint(self) -> CrawlCheckpoint | None:
        if not self.checkpoint_path.is_file():
            return None
        try:
            data = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
            return CrawlCheckpoint.from_dict(data)
        except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
            logger.warning("Ignoring unreadable crawl checkpoint %s: %s", self.checkpoint_path, exc)
            return None

    def save_checkpoint(self, checkpoint: CrawlCheckpoint) -> None:
        checkpoint.updated_at = self._now_iso()
        self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.checkpoint_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(checkpoint.to_dict(), indent=2), encoding="utf-8")
        tmp_path.replace(self.checkpoint_path)

    def add_records(self, records: list[TenderRecord], page_number: int) -> tuple[int, int]:
        """Insert records, deduplicating by GeM Bid ID. Returns (inserted_count, duplicate_count)."""
        inserted = 0
        duplicates = 0
        now = self._now_iso()
        with self._connect() as conn:
            for rec in records:
                bid_id = rec.source_tender_id.strip()
                existing = conn.execute(
                    "SELECT 1 FROM temp_tenders WHERE gem_bid_id = ?", (bid_id,)
                ).fetchone()
                if existing is not None:
                    duplicates += 1
                    continue
                open_str = rec.published_at.isoformat() if rec.published_at else (rec.status or "")
                close_str = rec.deadline_at.isoformat() if rec.deadline_at else ""
                conn.execute(
                    """
                    INSERT INTO temp_tenders (
                        gem_bid_id, title, dept_name, open_date, close_date,
                        canonical_url, raw_text, page_number, collected_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bid_id,
                        rec.title.strip(),
                        (rec.department or "").strip(),
                        open_str,
                        close_str,
                        str(rec.canonical_url),
                        rec.description or "",
                        page_number,
                        now,
                    ),
                )
                inserted += 1
        return inserted, duplicates

    def record_page_error(self, page_number: int, error_type: str, error_message: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO page_errors (page_number, error_type, error_message, recorded_at) VALUES (?, ?, ?, ?)",
                (page_number, error_type, error_message[:1000], self._now_iso()),
            )

    def get_all_records(self) -> list[TenderRecord]:
        """Return all deduplicated records currently in the temporary store."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT gem_bid_id, title, dept_name, open_date, close_date, canonical_url, raw_text FROM temp_tenders ORDER BY rowid"
            ).fetchall()
        results: list[TenderRecord] = []
        for row in rows:
            pub_dt = _parse_iso_optional(row["open_date"])
            dead_dt = _parse_iso_optional(row["close_date"])
            results.append(
                TenderRecord(
                    source="gem",
                    source_tender_id=row["gem_bid_id"],
                    canonical_url=row["canonical_url"],
                    title=row["title"],
                    department=row["dept_name"] or None,
                    published_at=pub_dt,
                    deadline_at=dead_dt,
                    description=row["raw_text"] or None,
                )
            )
        return results

    def get_page_errors(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT page_number, error_type, error_message, recorded_at FROM page_errors ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM temp_tenders").fetchone()[0])


def _parse_iso_optional(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
