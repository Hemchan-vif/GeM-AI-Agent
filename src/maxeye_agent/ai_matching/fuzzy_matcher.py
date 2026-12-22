"""Stage 2: RapidFuzz-powered fuzzy keyword and abbreviation matcher."""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from maxeye_agent.ai_matching.text_preprocessor import (
    expand_abbreviations,
    extract_domain_tokens,
    normalize_text,
)


@dataclass
class FuzzyMatchHit:
    matched: bool
    matched_keyword: str = ""
    matched_group: str = ""
    score: float = 0.0  # 0.0 to 1.0


class FuzzyMatcher:
    """Uses RapidFuzz token_set_ratio and WRatio with generic-word false-positive guards."""

    def __init__(self, keyword_entries: list[tuple[str, str]], threshold: float = 0.80):
        self.threshold = threshold
        self._entries: list[tuple[str, str, str, list[str]]] = []
        seen: set[str] = set()
        for term, group in keyword_entries:
            exp = expand_abbreviations(normalize_text(term))
            if not exp or exp in seen:
                continue
            domain_toks = extract_domain_tokens(exp)
            if not domain_toks:
                continue
            seen.add(exp)
            self._entries.append((term.strip(), group, exp, domain_toks))

    def match(self, title: str) -> FuzzyMatchHit:
        norm_title = normalize_text(title)
        if not norm_title:
            return FuzzyMatchHit(matched=False)
        exp_title = expand_abbreviations(norm_title)
        title_domain_tokens = extract_domain_tokens(exp_title)
        if not title_domain_tokens:
            return FuzzyMatchHit(matched=False)

        best_score = 0.0
        best_term = ""
        best_group = ""

        for orig_term, group, exp_kw, kw_domain_toks in self._entries:
            if not self._has_domain_overlap(kw_domain_toks, title_domain_tokens):
                continue
            # Combine token_set_ratio (phrase/order) and partial_ratio (handles typos inside longer titles)
            ts_score = fuzz.token_set_ratio(exp_kw, exp_title) / 100.0
            pr_score = fuzz.partial_ratio(exp_kw, exp_title) / 100.0
            combined = 0.35 * ts_score + 0.65 * pr_score
            if combined > best_score:
                best_score = combined
                best_term = orig_term
                best_group = group

        if best_score >= self.threshold:
            return FuzzyMatchHit(
                matched=True,
                matched_keyword=best_term,
                matched_group=best_group,
                score=round(best_score, 4),
            )
        return FuzzyMatchHit(
            matched=False,
            matched_keyword=best_term,
            matched_group=best_group,
            score=round(best_score, 4),
        )

    @staticmethod
    def _has_domain_overlap(kw_domain: list[str], title_domain: list[str]) -> bool:
        for ktok in kw_domain:
            for ttok in title_domain:
                if ktok == ttok or fuzz.ratio(ktok, ttok) >= 78.0:
                    return True
        return False
