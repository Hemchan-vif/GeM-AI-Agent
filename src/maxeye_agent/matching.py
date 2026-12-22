"""Hybrid 3-level keyword matching engine (Exact, Fuzzy, Local Semantic AI)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import requests

from maxeye_agent.ai_matching.matching_pipeline import MatchingPipeline
from maxeye_agent.knowledge import verified_product_text

logger = logging.getLogger(__name__)

WEIGHTS = {"technical": 35, "product": 25, "similarity": 15, "eligibility": 15, "deadline": 10}
DISQUALIFYING = re.compile(r"\b(not eligible|disqualified|ineligible|not permitted to bid|blacklisted)\b", re.I)

# Common technical abbreviations / domain synonyms to normalize during matching
ABBREVIATION_EXPANSIONS: dict[str, str] = {
    "hil": "hardware in loop",
    "bms": "battery management system",
    "evse": "electric vehicle supply equipment",
    "evcc": "electric vehicle communication controller",
    "secc": "supply equipment communication controller",
    "obc": "on board charger",
    "gnss": "global navigation satellite system",
    "gps": "global positioning system",
    "ivi": "in vehicle infotainment",
    "tcu": "telematics control unit",
    "ecu": "electronic control unit",
    "ate": "automated test equipment",
    "eol": "end of line",
    "v2g": "vehicle to grid",
    "ue": "user equipment",
    "bts": "base transceiver station",
    "daq": "data acquisition",
}

# Generic words that must not trigger a match on their own
GENERIC_TOKENS = frozenset(
    {
        "system",
        "systems",
        "test",
        "testing",
        "equipment",
        "device",
        "solution",
        "solutions",
        "service",
        "services",
        "supply",
        "procurement",
        "purchase",
        "unit",
        "units",
        "module",
        "station",
        "bench",
        "analyzer",
        "generator",
        "simulator",
        "simulation",
        "emulator",
        "emulation",
        "validation",
        "development",
        "network",
        "control",
        "controller",
        "digital",
        "mobile",
        "wireless",
        "vehicle",
        "automotive",
        "electronic",
        "electronics",
    }
)


def normalize_text(text: str) -> str:
    """Lowercase, normalize punctuation/hyphens/slashes, and collapse whitespace."""
    cleaned = re.sub(r"[-_/.,:;()\[\]{}+]+", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def expand_abbreviations(normalized: str) -> str:
    tokens = normalized.split()
    expanded: list[str] = []
    for tok in tokens:
        expanded.append(ABBREVIATION_EXPANSIONS.get(tok, tok))
    return " ".join(expanded)


@dataclass
class MatchResult:
    is_match: bool
    match_level: str  # "exact" | "fuzzy" | "semantic" | "none"
    matched_keyword: str = ""
    matched_group: str = ""
    score: float = 0.0
    classification: str = "Not Relevant"
    breakdown: dict[str, float] = field(default_factory=dict)


class HybridKeywordMatcher:
    """Three-level local matching engine: Exact -> RapidFuzz -> Semantic (Sentence Transformers) + Rules."""

    def __init__(
        self,
        keywords: list[str],
        *,
        fuzzy_threshold: float = 0.80,
        semantic_enabled: bool = True,
        semantic_model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        semantic_threshold: float = 0.55,
        semantic_batch_size: int = 64,
        matching_config_path: Path | None = None,
        keyword_groups_path: Path | None = None,
    ):
        self.keywords = [k.strip() for k in keywords if k.strip()]
        self._pipeline = MatchingPipeline(
            keywords=self.keywords,
            matching_config_path=matching_config_path,
            keyword_groups_path=keyword_groups_path,
            semantic_enabled=semantic_enabled,
            semantic_threshold=semantic_threshold,
            fuzzy_threshold=fuzzy_threshold,
            semantic_model_name=semantic_model_name,
            semantic_batch_size=semantic_batch_size,
        )

    def match_title(self, title: str) -> MatchResult:
        """Match a single bid title using the hybrid AI pipeline."""
        return self.match_titles([title])[0]

    def match_titles(self, titles: list[str]) -> list[MatchResult]:
        """Batch-match bid titles efficiently across all stages."""
        pipeline_results = self._pipeline.match_titles(titles)
        return [
            MatchResult(
                is_match=r.is_match,
                match_level=r.match_level,
                matched_keyword=r.matched_keyword,
                matched_group=r.matched_group,
                score=r.score,
                classification=r.classification,
                breakdown=r.breakdown,
            )
            for r in pipeline_results
        ]


# --- Legacy Gemini / baseline helpers retained for backward compatibility ---


class GeminiMatcher:
    """Structured AI matching grounded only in tender text and verified company capabilities."""

    def __init__(self, api_key: str, model: str = "gemini-3.8-flash", session=None):
        self.api_key = api_key
        self.model = model
        self.session = session or requests.Session()

    def evaluate(self, opportunity: dict, products: list[dict]) -> dict:
        verified = [
            {"name": p.get("name", ""), "capabilities": verified_product_text(p)}
            for p in products
            if verified_product_text(p)
        ]
        prompt = {
            "task": "Decide whether this public tender is relevant to the supplied company capabilities.",
            "rules": [
                "Match by meaning and technical requirements, not exact keyword overlap.",
                "Use only evidence in tender text and supplied verified capabilities; do not invent claims.",
                "Choose review when plausible but underspecified; choose not_relevant only when clearly unrelated.",
                "Eligibility is not established by relevance; never infer that the company qualifies.",
                "Return confidence as a number from 0 to 100.",
            ],
            "verified_capabilities": verified,
            "tender": {
                **{k: opportunity.get(k) for k in ("title", "department", "location", "deadline_at")},
                "description": str(opportunity.get("description") or "")[:24000],
            },
        }
        schema = {
            "type": "OBJECT",
            "properties": {
                "decision": {"type": "STRING", "enum": ["relevant", "review", "not_relevant"]},
                "confidence": {"type": "NUMBER"},
                "matched_products": {"type": "ARRAY", "items": {"type": "STRING"}},
                "evidence": {"type": "ARRAY", "items": {"type": "STRING"}},
                "gaps": {"type": "ARRAY", "items": {"type": "STRING"}},
            },
            "required": ["decision", "confidence", "matched_products", "evidence", "gaps"],
        }
        response = self.session.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
            params={"key": self.api_key},
            json={
                "contents": [{"parts": [{"text": json.dumps(prompt, ensure_ascii=False)}]}],
                "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema},
            },
            timeout=45,
        )
        response.raise_for_status()
        answer = json.loads(response.json()["candidates"][0]["content"]["parts"][0]["text"])
        decision = answer["decision"]
        confidence = max(0.0, min(100.0, float(answer["confidence"])))
        if decision not in {"relevant", "review", "not_relevant"}:
            raise ValueError("Unsupported AI match decision")
        score = confidence if decision == "relevant" else min(confidence, 59.0) if decision == "review" else 0.0
        evidence = "; ".join(answer["evidence"][:5]) or "No evidence returned."
        explanation = f"AI evidence: {evidence}"
        if answer["gaps"]:
            explanation += " Gaps: " + "; ".join(answer["gaps"][:5])
        return {
            "matched_products": answer["matched_products"],
            "score": score,
            "eligibility": "unknown",
            "technical_gaps": answer["gaps"],
            "mandatory_warnings": [],
            "score_breakdown": {"ai_confidence": confidence},
            "explanation": explanation,
            "ai_match_status": decision,
        }


def evaluate_with_fallback(opportunity: dict, products: list[dict], matcher: GeminiMatcher | None) -> dict:
    if matcher is not None:
        try:
            return matcher.evaluate(opportunity, products)
        except (requests.RequestException, KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
            logger.warning("AI match failed (%s); retaining tender for review", type(exc).__name__)
    result = evaluate_opportunity(opportunity, products)
    result["ai_match_status"] = "ai_unavailable"
    result["explanation"] += " AI match unavailable or unconfigured; retain for human review."
    return result


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def evaluate_opportunity(opportunity: dict, products: list[dict]) -> dict:
    text = " ".join(str(opportunity.get(k) or "") for k in ("title", "description"))
    lower_text = text.lower()
    matched = []
    technical = 0.0
    product_score = 0.0
    for product in products:
        name = str(product.get("name", ""))
        cap_text = verified_product_text(product)
        if name and name.lower() in lower_text:
            matched.append(name)
            product_score = max(product_score, 100.0)
            if cap_text:
                technical = max(
                    technical,
                    min(100.0, 35.0 + 65.0 * len(_token_set(cap_text) & _token_set(text)) / max(1, len(_token_set(cap_text)))),
                )

    terms = [p.lower() for p in matched]
    exact = any(term in lower_text for term in terms) if terms else False
    similarity = 100.0 if exact else 0.0
    warning = bool(DISQUALIFYING.search(text))
    eligibility = 0.0 if warning else 50.0
    deadline_score = 0.0
    raw_deadline = opportunity.get("deadline_at")
    if raw_deadline:
        try:
            deadline = datetime.fromisoformat(str(raw_deadline).replace("Z", "+00:00"))
            days = (deadline - datetime.now(UTC)).total_seconds() / 86400
            deadline_score = 100.0 if days >= 14 else 60.0 if days >= 7 else 20.0 if days > 0 else 0.0
        except ValueError:
            logger.warning("Could not parse tender deadline for scoring")

    breakdown = {
        "technical": round(technical * WEIGHTS["technical"] / 100, 2),
        "product": round(product_score * WEIGHTS["product"] / 100, 2),
        "similarity": round(similarity * WEIGHTS["similarity"] / 100, 2),
        "eligibility": round(eligibility * WEIGHTS["eligibility"] / 100, 2),
        "deadline": round(deadline_score * WEIGHTS["deadline"] / 100, 2),
    }
    score = round(sum(breakdown.values()), 2)
    if warning:
        score = 0.0
    explanation = "Exact product-name match." if matched else "No exact product-name match; semantic matching is not yet configured."
    if warning:
        explanation += " Tender text contains a mandatory eligibility warning; score set to zero pending review."
    return {
        "matched_products": matched,
        "score": score,
        "eligibility": "warning" if warning else "unknown",
        "technical_gaps": [] if technical else ["Technical compatibility is unverified from the current knowledge base."],
        "mandatory_warnings": ["Possible disqualification language found; human review required."] if warning else [],
        "score_breakdown": breakdown,
        "explanation": explanation,
    }


def persist_evaluation(db, opportunity_id: str, evaluation: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            """UPDATE opportunities SET matched_products_json=?, score=?, eligibility=?,
               technical_gaps_json=?, explanation=?, score_breakdown_json=?, mandatory_warnings_json=?,
               ai_match_status=? WHERE id=?""",
            (
                json.dumps(evaluation["matched_products"]),
                evaluation["score"],
                evaluation["eligibility"],
                json.dumps(evaluation["technical_gaps"]),
                evaluation["explanation"],
                json.dumps(evaluation["score_breakdown"]),
                json.dumps(evaluation["mandatory_warnings"]),
                evaluation.get("ai_match_status", "review"),
                opportunity_id,
            ),
        )
