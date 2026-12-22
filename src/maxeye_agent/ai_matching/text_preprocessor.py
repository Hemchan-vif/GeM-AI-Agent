"""Text preprocessing and normalization utilities for tender titles and keywords."""

from __future__ import annotations

import re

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
    "pnt": "positioning navigation timing",
    "sdr": "software defined radio",
}

GENERIC_TOKENS = frozenset(
    {
        "system",
        "systems",
        "test",
        "testing",
        "equipment",
        "device",
        "devices",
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
        "software",
        "hardware",
        "instrument",
        "instruments",
        "setup",
        "machine",
    }
)


def normalize_text(text: str | None) -> str:
    """Lowercase, normalize punctuation/hyphens/slashes, and collapse whitespace."""
    if not text:
        return ""
    cleaned = re.sub(r"[-_/.,:;()\[\]{}+&]+", " ", str(text).lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def expand_abbreviations(normalized: str) -> str:
    """Expand known technical abbreviations while preserving word boundaries."""
    if not normalized:
        return ""
    return " ".join(ABBREVIATION_EXPANSIONS.get(tok, tok) for tok in normalized.split())


def extract_domain_tokens(normalized: str) -> list[str]:
    """Return tokens excluding generic procurement/engineering words."""
    return [tok for tok in normalized.split() if tok and tok not in GENERIC_TOKENS]
