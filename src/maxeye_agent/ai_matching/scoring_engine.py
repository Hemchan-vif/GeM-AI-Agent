"""Configurable weighted scoring and relevance classification engine."""

from __future__ import annotations

from dataclasses import dataclass

from maxeye_agent.ai_matching.exact_matcher import ExactMatchHit
from maxeye_agent.ai_matching.fuzzy_matcher import FuzzyMatchHit
from maxeye_agent.ai_matching.semantic_matcher import SemanticMatchHit
from maxeye_agent.ai_matching.technical_rule_engine import RuleEvaluation


@dataclass
class ScoredMatch:
    score: float  # 0.0 to 100.0
    classification: str  # "Highly Relevant" | "Relevant" | "Potentially Relevant" | "Not Relevant"
    is_relevant: bool
    match_level: str  # "exact" | "fuzzy" | "semantic" | "none"
    matched_keyword: str
    matched_group: str
    breakdown: dict[str, float]


class ScoringEngine:
    """Normalizes Exact (35%), Fuzzy (15%), Semantic (35%), and Technical Context (15%) into 0-100."""

    def __init__(
        self,
        *,
        weights: dict[str, float] | None = None,
        classification_thresholds: dict[str, float] | None = None,
        min_excel_score: float = 50.0,
        semantic_alone_cap: float = 45.0,
    ):
        w = weights or {}
        self.w_exact = float(w.get("exact", 35))
        self.w_fuzzy = float(w.get("fuzzy", 15))
        self.w_semantic = float(w.get("semantic", 35))
        self.w_tech = float(w.get("technical_context", 15))

        t = classification_thresholds or {}
        self.th_high = float(t.get("highly_relevant", 85))
        self.th_relevant = float(t.get("relevant", 70))
        self.th_potential = float(t.get("potentially_relevant", 50))
        self.min_excel_score = float(min_excel_score)
        self.semantic_alone_cap = float(semantic_alone_cap)

    def score(
        self,
        exact: ExactMatchHit,
        fuzzy: FuzzyMatchHit,
        semantic: SemanticMatchHit,
        rules: RuleEvaluation,
    ) -> ScoredMatch:
        exact_pts = (exact.score if exact.matched else 0.0) * self.w_exact
        fuzzy_pts = (fuzzy.score if fuzzy.matched else 0.0) * self.w_fuzzy
        sem_pts = (semantic.score if semantic.matched else 0.0) * self.w_semantic
        tech_pts = rules.technical_score * self.w_tech

        # If exact or strong fuzzy matched, missing semantic signal (e.g. offline/disabled) shouldn't drag score below threshold
        if exact.matched:
            fuzzy_pts = max(fuzzy_pts, self.w_fuzzy)
            if not semantic.matched:
                sem_pts = max(sem_pts, self.w_semantic * 0.75)
        elif fuzzy.matched and not semantic.matched:
            sem_pts = max(sem_pts, self.w_semantic * fuzzy.score * 0.85)

        raw_score = exact_pts + fuzzy_pts + sem_pts + tech_pts - rules.negative_penalty

        # Guard: Do not treat semantic similarity alone as proof of relevance without technical context
        if not exact.matched and not fuzzy.matched and rules.technical_score == 0.0:
            raw_score = min(raw_score, self.semantic_alone_cap)

        final_score = round(max(0.0, min(100.0, raw_score)), 2)

        if final_score >= self.th_high:
            classification = "Highly Relevant"
        elif final_score >= self.th_relevant:
            classification = "Relevant"
        elif final_score >= self.th_potential:
            classification = "Potentially Relevant"
        else:
            classification = "Not Relevant"

        is_relevant = final_score >= self.min_excel_score

        if exact.matched:
            match_level = "exact"
            matched_kw = exact.matched_keyword
            matched_grp = exact.matched_group
        elif fuzzy.matched:
            match_level = "fuzzy"
            matched_kw = fuzzy.matched_keyword
            matched_grp = fuzzy.matched_group
        elif semantic.matched and is_relevant:
            match_level = "semantic"
            matched_kw = semantic.matched_keyword
            matched_grp = semantic.matched_group
        else:
            match_level = "none"
            matched_kw = semantic.matched_keyword or fuzzy.matched_keyword or ""
            matched_grp = semantic.matched_group or fuzzy.matched_group or ""

        return ScoredMatch(
            score=final_score,
            classification=classification,
            is_relevant=is_relevant,
            match_level=match_level,
            matched_keyword=matched_kw,
            matched_group=matched_grp,
            breakdown={
                "exact": round(exact_pts, 2),
                "fuzzy": round(fuzzy_pts, 2),
                "semantic": round(sem_pts, 2),
                "technical_context": round(tech_pts, 2),
                "negative_penalty": round(rules.negative_penalty, 2),
            },
        )
