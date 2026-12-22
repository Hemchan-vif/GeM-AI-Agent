import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


def load_knowledge(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("products"), list):
        raise ValueError("Company knowledge file must contain a products list")
    return data


def load_keywords(path: Path) -> list[str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    values = data.get("keywords", []) if isinstance(data, dict) else []
    return list(dict.fromkeys(str(v).strip() for v in values if str(v).strip()))


def verified_product_text(product: dict) -> str:
    """Only return capabilities explicitly marked verified and backed by a source URL."""
    if product.get("verification_status") != "verified":
        return ""
    if not product.get("source_urls"):
        logger.warning("Verified knowledge entry without sources: %s", product.get("id"))
        return ""
    return " ".join(str(x) for x in product.get("verified_capabilities", []))
