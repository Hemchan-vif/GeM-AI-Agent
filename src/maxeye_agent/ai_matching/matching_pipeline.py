"""End-to-end hybrid AI matching pipeline optimized for 40k-50k tender titles."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from maxeye_agent.ai_matching.exact_matcher import ExactMatcher
from maxeye_agent.ai_matching.fuzzy_matcher import FuzzyMatcher
from maxeye_agent.ai_matching.scoring_engine import ScoringEngine
from maxeye_agent.ai_matching.semantic_matcher import SemanticMatchHit, SemanticMatcher
from maxeye_agent.ai_matching.technical_rule_engine import TechnicalRuleEngine

logger = logging.getLogger(__name__)


@dataclass
class PipelineMatchResult:
    is_match: bool
    match_level: str
    matched_keyword: str = ""
    matched_group: str = ""
    score: float = 0.0  # 0 to 100
    classification: str = "Not Relevant"
    breakdown: dict[str, float] = field(default_factory=dict)


def load_matching_config(path: Path | None) -> dict:
    if path and path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def load_keyword_groups(
    groups_json_path: Path | None,
    extra_keywords: list[str] | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    """Return (keyword_entries, semantic_references) from JSON groups + YAML keywords."""
    keyword_entries: list[tuple[str, str]] = []
    semantic_refs: list[tuple[str, str, str]] = []
    seen_terms: set[str] = set()

    if groups_json_path and groups_json_path.is_file():
        data = json.loads(groups_json_path.read_text(encoding="utf-8"))
        for grp in data.get("groups", []):
            grp_name = str(grp.get("name") or grp.get("id") or "maxeye")
            desc = str(grp.get("description") or "").strip()
            if desc:
                semantic_refs.append((grp_name, grp_name, desc))
            for kw in list(grp.get("keywords", [])) + list(grp.get("synonyms", [])):
                clean = str(kw).strip()
                if clean and clean.lower() not in seen_terms:
                    seen_terms.add(clean.lower())
                    keyword_entries.append((clean, grp_name))
                    semantic_refs.append((clean, grp_name, clean))

    for kw in extra_keywords or []:
        clean = str(kw).strip()
        if clean and clean.lower() not in seen_terms:
            seen_terms.add(clean.lower())
            keyword_entries.append((clean, "general"))
            semantic_refs.append((clean, "general", clean))

    return keyword_entries, semantic_refs


class MatchingPipeline:
    """Orchestrates Exact, RapidFuzz, Technical Rules, and Sentence-Transformer Semantic matching."""

    def __init__(
        self,
        *,
        keywords: list[str] | None = None,
        matching_config_path: Path | None = None,
        keyword_groups_path: Path | None = None,
        semantic_enabled: bool = True,
        semantic_threshold: float | None = None,
        fuzzy_threshold: float | None = None,
        semantic_model_name: str | None = None,
        semantic_batch_size: int | None = None,
    ):
        cfg = load_matching_config(matching_config_path)
        keyword_entries, semantic_refs = load_keyword_groups(keyword_groups_path, keywords)

        f_thresh = fuzzy_threshold if fuzzy_threshold is not None else float(cfg.get("fuzzy_threshold", 0.80))
        s_thresh = semantic_threshold if semantic_threshold is not None else float(cfg.get("semantic_threshold", 0.55))
        s_model = semantic_model_name or str(cfg.get("semantic_model_name", "sentence-transformers/all-MiniLM-L6-v2"))
        s_batch = semantic_batch_size or int(cfg.get("semantic_batch_size", 64))

        self.exact_matcher = ExactMatcher(keyword_entries)
        self.fuzzy_matcher = FuzzyMatcher(keyword_entries, threshold=f_thresh)
        self.rule_engine = TechnicalRuleEngine(
            keyword_entries,
            negative_keywords=cfg.get("negative_keywords"),
            negative_penalty=float(cfg.get("negative_penalty", 30.0)),
        )
        self.semantic_matcher = SemanticMatcher(
            semantic_refs,
            model_name=s_model,
            threshold=s_thresh,
            batch_size=s_batch,
            enabled=semantic_enabled,
        )
        self.scoring_engine = ScoringEngine(
            weights=cfg.get("weights"),
            classification_thresholds=cfg.get("classification_thresholds"),
            min_excel_score=float(cfg.get("min_excel_score", 50.0)),
            semantic_alone_cap=float(cfg.get("semantic_alone_cap", 45.0)),
        )

    def match_titles(self, titles: list[str]) -> list[PipelineMatchResult]:
        if not titles:
            return []

        logger.info("Running Exact + RapidFuzz + Rule evaluation on %d titles...", len(titles))
        exact_hits = [self.exact_matcher.match(t) for t in titles]
        fuzzy_hits = [
            self.fuzzy_matcher.match(t) if not exact_hits[i].matched else None
            for i, t in enumerate(titles)
        ]

        from maxeye_agent.ai_matching.fuzzy_matcher import FuzzyMatchHit

        rule_evals = [
            self.rule_engine.evaluate(
                t,
                has_strong_positive=bool(exact_hits[i].matched or (fuzzy_hits[i] is not None and fuzzy_hits[i].matched)),
            )
            for i, t in enumerate(titles)
        ]

        # Only run Semantic AI on candidates that aren't already exact-matched and have technical/fuzzy signal
        # (titles with 0 exact, 0 fuzzy, and 0 technical context are capped below min_excel_score anyway)
        sem_indices = [
            i
            for i, t in enumerate(titles)
            if (t or "").strip()
            and not exact_hits[i].matched
            and (
                (fuzzy_hits[i] is not None and fuzzy_hits[i].matched)
                or rule_evals[i].technical_score > 0.0
            )
        ]
        logger.info("Semantic AI evaluating %d/%d candidate titles...", len(sem_indices), len(titles))
        sem_hits: list[SemanticMatchHit] = [SemanticMatchHit(matched=False) for _ in titles]
        if sem_indices:
            batch_results = self.semantic_matcher.match_batch([titles[i] for i in sem_indices])
            for idx, hit in zip(sem_indices, batch_results):
                sem_hits[idx] = hit

        results: list[PipelineMatchResult] = []
        for i in range(len(titles)):
            ex = exact_hits[i]
            fz = fuzzy_hits[i] or FuzzyMatchHit(matched=False)
            sm = sem_hits[i]
            rules = rule_evals[i]
            scored = self.scoring_engine.score(ex, fz, sm, rules)
            results.append(
                PipelineMatchResult(
                    is_match=scored.is_relevant,
                    match_level=scored.match_level,
                    matched_keyword=scored.matched_keyword,
                    matched_group=scored.matched_group,
                    score=scored.score,
                    classification=scored.classification,
                    breakdown=scored.breakdown,
                )
            )
        return results
