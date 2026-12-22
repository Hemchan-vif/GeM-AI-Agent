import sqlite3
from pathlib import Path

from maxeye_agent.database import Database
from maxeye_agent.models import TenderRecord


def test_database_tracks_new_unchanged_and_modified_records(tmp_path):
    schema = tmp_path / "schema.sql"
    schema.write_text((Path(__file__).parents[1] / "schema" / "sqlite.sql").read_text())
    db = Database(tmp_path / "agent.db")
    db.initialize(schema)
    record = TenderRecord(
        source="gem", source_tender_id="BID-1", canonical_url="https://example.org/bid/1",
        title="GNSS Simulator",
    )
    assert db.upsert(record) == "new"
    assert db.upsert(record) == "unchanged"
    updated = record.model_copy(update={"title": "GNSS Simulator procurement"})
    assert db.upsert(updated) == "modified"
    with sqlite3.connect(tmp_path / "agent.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM opportunity_snapshots").fetchone()[0] == 2
