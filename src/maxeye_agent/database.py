import hashlib
import json
import logging
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from maxeye_agent.models import TenderRecord

logger = logging.getLogger(__name__)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Database:
    def __init__(self, path: Path):
        self.path = path

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self, schema_path: Path) -> None:
        with self.connect() as conn:
            conn.executescript(schema_path.read_text(encoding="utf-8"))
            existing = {row[1] for row in conn.execute("PRAGMA table_info(opportunities)")}
            migrations = {
                "score_breakdown_json": "TEXT NOT NULL DEFAULT '{}'",
                "mandatory_warnings_json": "TEXT NOT NULL DEFAULT '[]'",
                "ai_match_status": "TEXT NOT NULL DEFAULT 'pending'",
            }
            for name, definition in migrations.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE opportunities ADD COLUMN {name} {definition}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_opportunities_ai_match_status ON opportunities(ai_match_status)")

    def start_run(self, action: str) -> str:
        run_id = str(uuid.uuid4())
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO collection_runs(id, started_at, action, status) VALUES (?, ?, ?, ?)",
                (run_id, utc_now(), action, "running"),
            )
        return run_id

    def finish_run(self, run_id: str, *, status: str, sources: dict, discovered: int,
                   modified: int, error_summary: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                """UPDATE collection_runs SET finished_at=?, status=?, sources_json=?,
                   discovered_count=?, modified_count=?, error_summary=? WHERE id=?""",
                (utc_now(), status, json.dumps(sources), discovered, modified, error_summary, run_id),
            )

    def upsert(self, record: TenderRecord) -> str:
        data = record.normalized()
        raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        now = utc_now()
        opportunity_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{record.source}:{record.source_tender_id}"))
        with self.connect() as conn:
            previous = conn.execute(
                "SELECT content_hash FROM opportunities WHERE source=? AND source_tender_id=?",
                (record.source, record.source_tender_id),
            ).fetchone()
            is_new = previous is None
            is_modified = previous is not None and previous["content_hash"] != digest
            conn.execute(
                """INSERT INTO opportunities
                   (id, source, source_tender_id, canonical_url, title, department, location,
                    estimated_value, emd, published_at, deadline_at, status, description,
                    first_seen_at, last_seen_at, content_hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(source, source_tender_id) DO UPDATE SET
                    canonical_url=excluded.canonical_url, title=excluded.title,
                    department=excluded.department, location=excluded.location,
                    estimated_value=excluded.estimated_value, emd=excluded.emd,
                    published_at=excluded.published_at, deadline_at=excluded.deadline_at,
                    status=excluded.status, description=excluded.description,
                    last_seen_at=excluded.last_seen_at,
                    ai_match_status=CASE WHEN opportunities.content_hash <> excluded.content_hash
                                         THEN 'pending' ELSE opportunities.ai_match_status END,
                    content_hash=excluded.content_hash""",
                (opportunity_id, record.source, record.source_tender_id, data["canonical_url"],
                 record.title, record.department, record.location, record.estimated_value,
                 record.emd, data["published_at"], data["deadline_at"], record.status,
                 record.description, now, now, digest),
            )
            if is_new or is_modified:
                conn.execute(
                    "INSERT OR IGNORE INTO opportunity_snapshots VALUES (?, ?, ?, ?)",
                (opportunity_id, now, digest, raw),
                )
        logger.debug("Stored tender source=%s id=%s new=%s modified=%s", record.source,
                     record.source_tender_id, is_new, is_modified)
        return "new" if is_new else "modified" if is_modified else "unchanged"
