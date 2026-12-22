"""Python-based technical context & negative-keyword rule engine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from maxeye_agent.ai_matching.text_preprocessor import expand_abbreviations, extract_domain_tokens, normalize_text


@dataclass
class RuleEvaluation:
    technical_score: float  # 0.0 to 1.0
    negative_penalty: float  # 0.0 to 1.0
    matched_domain_terms: list[str] = field(default_factory=list)
    matched_negative_terms: list[str] = field(default_factory=list)


class TechnicalRuleEngine:
    """Evaluates positive domain-specific technical evidence and negative exclusions."""

    def __init__(
        self,
        keyword_entries: list[tuple[str, str]],
        negative_keywords: list[str] | None = None,
        negative_penalty: float = 30.0,
    ):
        domain_vocab: set[str] = set()
        for term, _ in keyword_entries:
            exp = expand_abbreviations(normalize_text(term))
            domain_vocab.update(tok for tok in extract_domain_tokens(exp) if len(tok) >= 2)
        self.domain_vocab = frozenset(domain_vocab)
        self.negative_patterns = [
            (nk, re.compile(rf"(?<![a-z0-9]){re.escape(normalize_text(nk))}(?![a-z0-9])"))
            for nk in (negative_keywords or [])
            if normalize_text(nk)
        ]
        self.negative_penalty = max(0.0, float(negative_penalty))

    def evaluate(self, title: str, *, has_strong_positive: bool = False) -> RuleEvaluation:
        norm = normalize_text(title)
        if not norm:
            return RuleEvaluation(technical_score=0.0, negative_penalty=0.0)

        exp = expand_abbreviations(norm)
        title_domain = extract_domain_tokens(exp)
        matched_domain = sorted({tok for tok in title_domain if tok in self.domain_vocab})

        # 1 domain token -> 0.50, 2 -> 0.80, 3+ -> 1.0
        if len(matched_domain) >= 3:
            tech_score = 1.0
        elif len(matched_domain) == 2:
            tech_score = 0.80
        elif len(matched_domain) == 1:
            tech_score = 0.50
        else:
            tech_score = 0.0

        matched_neg = [nk for nk, pat in self.negative_patterns if pat.search(norm)]
        # Never blindly reject when strong positive technical evidence is present
        if matched_neg and not has_strong_positive and len(matched_domain) < 2:
            penalty = self.negative_penalty
        elif matched_neg:
            penalty = self.negative_penalty * 0.25
        else:
            penalty = 0.0

        return RuleEvaluation(
            technical_score=tech_score,
            negative_penalty=penalty,
            matched_domain_terms=matched_domain,
            matched_negative_terms=matched_neg,
        )
