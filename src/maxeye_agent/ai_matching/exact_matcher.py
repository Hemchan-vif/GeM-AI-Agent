"""Stage 1: Exact keyword, synonym, and product-terminology matcher."""

from __future__ import annotations

import re
from dataclasses import dataclass

from maxeye_agent.ai_matching.text_preprocessor import expand_abbreviations, normalize_text


@dataclass
class ExactMatchHit:
    matched: bool
    matched_keyword: str = ""
    matched_group: str = ""
    score: float = 0.0  # 0.0 to 1.0


class ExactMatcher:
    """Word-boundary-safe exact matcher over normalized keywords and synonyms."""

    def __init__(self, keyword_entries: list[tuple[str, str]]):
        """keyword_entries: list of (term, group_name)."""
        self._patterns: list[tuple[str, str, re.Pattern[str], re.Pattern[str] | None]] = []
        seen: set[str] = set()
        for term, group in keyword_entries:
            norm = normalize_text(term)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            exp = expand_abbreviations(norm)
            pat_norm = re.compile(rf"(?<![a-z0-9]){re.escape(norm)}(?![a-z0-9])")
            pat_exp = (
                re.compile(rf"(?<![a-z0-9]){re.escape(exp)}(?![a-z0-9])")
                if exp != norm
                else None
            )
            self._patterns.append((term.strip(), group, pat_norm, pat_exp))

    def match(self, title: str) -> ExactMatchHit:
        norm_title = normalize_text(title)
        if not norm_title:
            return ExactMatchHit(matched=False)
        exp_title = expand_abbreviations(norm_title)

        for orig_term, group, pat_norm, pat_exp in self._patterns:
            if pat_norm.search(norm_title) or pat_norm.search(exp_title):
                return ExactMatchHit(matched=True, matched_keyword=orig_term, matched_group=group, score=1.0)
            if pat_exp is not None and pat_exp.search(exp_title):
                return ExactMatchHit(matched=True, matched_keyword=orig_term, matched_group=group, score=0.95)
        return ExactMatchHit(matched=False)
