from maxeye_agent.matching import HybridKeywordMatcher


KEYWORDS = [
    "GNSS Simulator",
    "Battery Cell Simulator",
    "Cellular Network Emulator",
    "EV Charging Simulator",
    "Hardware in Loop",
    "RF Signal Generator",
]


def test_level1_exact_matching_normalizes_case_and_punctuation():
    matcher = HybridKeywordMatcher(KEYWORDS, semantic_enabled=False)
    res = matcher.match_title("Procurement of gnss-simulator for Lab")
    assert res.is_match is True
    assert res.match_level == "exact"
    assert res.matched_keyword == "GNSS Simulator"


def test_level1_avoids_substring_false_positive():
    matcher = HybridKeywordMatcher(["RF", "UE"], semantic_enabled=False)
    res = matcher.match_title("Surface cleaning equipment for Guest House")
    assert res.is_match is False


def test_level2_fuzzy_matching_handles_variations_and_abbreviations():
    matcher = HybridKeywordMatcher(KEYWORDS, fuzzy_threshold=0.80, semantic_enabled=False)
    res = matcher.match_title("Supply of Battery Cell Simulater Unit")
    assert res.is_match is True
    assert res.match_level in {"exact", "fuzzy"}
    assert res.matched_keyword == "Battery Cell Simulator"

    res_hil = matcher.match_title("Automated HIL Test Bench")
    assert res_hil.is_match is True
    assert res_hil.matched_keyword == "Hardware in Loop"


def test_unmatched_generic_tenders_are_excluded():
    matcher = HybridKeywordMatcher(KEYWORDS, semantic_enabled=False)
    for unrelated in [
        "Double Needle Machine With low back rest stool",
        "Supply of Office Chairs and Tables",
        "Annual Maintenance Contract for Housekeeping Services",
    ]:
        res = matcher.match_title(unrelated)
        assert res.is_match is False, f"Unexpected match for {unrelated}: {res}"
