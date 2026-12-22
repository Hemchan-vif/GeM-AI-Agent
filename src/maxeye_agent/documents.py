import logging
from pathlib import Path

import requests

logger = logging.getLogger(__name__)


def extract_pdf_text(url: str, cache_dir: Path, *, timeout: int = 45, max_bytes: int = 30_000_000) -> str:
    """Fetch a public/authorized PDF and extract text; refuses oversized responses."""
    response = requests.get(url, timeout=timeout, stream=True, headers={"User-Agent": "MaxEyeTenderAgent/0.1"})
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").lower()
    if "pdf" not in content_type and not url.lower().split("?")[0].endswith(".pdf"):
        raise ValueError("Document is not identified as a PDF")
    chunks, total = [], 0
    for chunk in response.iter_content(1024 * 64):
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("PDF exceeds configured maximum download size")
        chunks.append(chunk)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "document.pdf"
    path.write_bytes(b"".join(chunks))
    try:
        import fitz
        with fitz.open(path) as pdf:
            return "\n".join(page.get_text() for page in pdf)
    except ImportError:
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                return "\n".join(page.extract_text() or "" for page in pdf.pages)
        except ImportError as exc:
            raise RuntimeError("Install the documents extra: py -m pip install -e .[documents]") from exc
