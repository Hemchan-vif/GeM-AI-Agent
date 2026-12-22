from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from maxeye_agent.ai_matching.matching_pipeline import MatchingPipeline
from maxeye_agent.excel_store import ExcelTenderStore
from maxeye_agent.models import TenderRecord

ROOT = Path(__file__).resolve().parents[1]
MATCHING_CFG = ROOT / "config" / "matching_config.json"
KEYWORD_GROUPS = ROOT / "config" / "maxeye_keywords.json"
IST = ZoneInfo("Asia/Kolkata")


def _build_pipeline(*, semantic_enabled: bool = True) -> MatchingPipeline:
    return MatchingPipeline(
        matching_config_path=MATCHING_CFG,
        keyword_groups_path=KEYWORD_GROUPS,
        semantic_enabled=semantic_enabled,
    )


def test_1_to_8_matching_scenarios():
    pipeline = _build_pipeline(semantic_enabled=True)

    # 1. Exact product keyword match
    r_exact = pipeline.match_titles(["Supply of Multi-Constellation GNSS Simulator"])[0]
    assert r_exact.is_match is True
    assert r_exact.match_level == "exact"
    assert r_exact.score >= 70.0

    # 2. Synonym-based match
    r_syn = pipeline.match_titles(["Procurement of PNT Simulator and Satnav Simulator"])[0]
    assert r_syn.is_match is True
    assert r_syn.score >= 50.0

    # 3. Spelling variation (RapidFuzz)
    r_spell = pipeline.match_titles(["Battery Cell Simulater Test Bench"])[0]
    assert r_spell.is_match is True
    assert r_spell.match_level in {"exact", "fuzzy"}

    # 4. Semantically related title without exact keyword (CPU all-MiniLM-L6-v2)
    r_sem = pipeline.match_titles(["Satellite Navigation Signal Emulation and Receiver Validation Bench"])[0]
    assert r_sem.is_match is True
    assert r_sem.score >= 50.0

    # 5. Generic unrelated tender (anti-false-positive guard)
    for unrelated in [
        "Supply of Office Furniture and Wooden Tables",
        "Annual Housekeeping and Janitorial Equipment Supply",
        "Testing System for Hospital Surgical Instruments",
    ]:
        r_unrel = pipeline.match_titles([unrelated])[0]
        assert r_unrel.is_match is False, f"False positive on {unrelated}: {r_unrel}"

    # 6. Tender with a positive keyword and a negative keyword (must NOT blindly reject)
    r_mixed = pipeline.match_titles(["GNSS Simulator Lab Setup with Office Chair"])[0]
    assert r_mixed.is_match is True

    # 8. Missing or empty title
    r_empty = pipeline.match_titles(["", "   ", None])[0]
    assert r_empty.is_match is False
    assert r_empty.score == 0.0


def test_9_and_10_batch_processing_cpu_only():
    pipeline = _build_pipeline(semantic_enabled=True)
    sample_titles = [
        "GNSS Simulator for Aerospace Lab",
        "Battery Cell Simulator 12 Channel",
        "Supply of Office Stationery and Paper",
        "5G NR Cellular Network Emulator",
        "Housekeeping Cleaning Material",
    ] * 100  # 500 titles batch
    results = pipeline.match_titles(sample_titles)
    assert len(results) == 500
    assert results[0].is_match is True
    assert results[2].is_match is False


def test_precision_recall_on_labelled_dataset():
    pipeline = _build_pipeline(semantic_enabled=True)
    labelled = [
        ("NavIC and GPS Multi-Constellation GNSS Simulator", True),
        ("Programmable Battery Cell Emulator for BMS HIL Testing", True),
        ("5G gNodeB Cellular Network Emulator Testbed", True),
        ("EVSE Smart Charging Protocol Conformance Tester", True),
        ("Automotive In-Vehicle Infotainment RF Signal Generator", True),
        ("NI PXIe Automated Test Equipment Bench", True),
        ("Double Needle Sewing Machine with Stool", False),
        ("Supply of Desktop Computers and Printers", False),
        ("Annual Maintenance Contract for Security Guards", False),
        ("Hospital Bedside Patient Monitor Equipment", False),
        ("Catering Services for Training Institute", False),
        ("Generic Software License for Payroll System", False),
    ]
    preds = pipeline.match_titles([t for t, _ in labelled])
    tp = sum(1 for p, (_, y) in zip(preds, labelled) if p.is_match and y)
    fp = sum(1 for p, (_, y) in zip(preds, labelled) if p.is_match and not y)
    fn = sum(1 for p, (_, y) in zip(preds, labelled) if not p.is_match and y)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    assert precision == 1.0, f"Expected 1.0 precision, got {precision} (fp={fp})"
    assert recall == 1.0, f"Expected 1.0 recall, got {recall} (fn={fn})"


def test_7_and_12_duplicate_bid_id_and_excel_integration(tmp_path):
    pipeline = _build_pipeline(semantic_enabled=False)
    candidates = [
        TenderRecord(
            source="gem",
            source_tender_id="GEM/2026/B/9001",
            canonical_url="https://bidplus.gem.gov.in/showbidDocument/9001",
            title="GNSS Simulator",
            department="ISRO",
            published_at=datetime(2026, 12, 10, 10, 0, tzinfo=IST),
            deadline_at=datetime(2026, 12, 30, 15, 0, tzinfo=IST),
        ),
        TenderRecord(
            source="gem",
            source_tender_id="GEM/2026/B/9001",  # Duplicate Bid ID
            canonical_url="https://bidplus.gem.gov.in/showbidDocument/9001",
            title="GNSS Simulator",
            department="ISRO",
            published_at=datetime(2026, 12, 10, 10, 0, tzinfo=IST),
            deadline_at=datetime(2026, 12, 30, 15, 0, tzinfo=IST),
        ),
        TenderRecord(
            source="gem",
            source_tender_id="GEM/2026/B/9002",
            canonical_url="https://bidplus.gem.gov.in/showbidDocument/9002",
            title="Office Wooden Chairs",
            department="Admin",
            published_at=datetime(2026, 12, 10, 10, 0, tzinfo=IST),
            deadline_at=datetime(2026, 12, 30, 15, 0, tzinfo=IST),
        ),
    ]
    results = pipeline.match_titles([c.title for c in candidates])
    matched = [c for c, r in zip(candidates, results) if r.is_match]
    assert len(matched) == 2  # both 9001 entries matched, 9002 excluded

    store = ExcelTenderStore(tmp_path / "tenders.xlsx", worksheet_name="Bids")
    sync = store.upsert_tenders(matched)
    assert sync.inserted == 1
    assert sync.total_records == 1
