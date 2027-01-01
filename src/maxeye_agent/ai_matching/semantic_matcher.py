"""Stage 3: CPU-only Sentence Transformers semantic similarity matcher with embedding cache."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class SemanticMatchHit:
    matched: bool
    matched_keyword: str = ""
    matched_group: str = ""
    score: float = 0.0  # 0.0 to 1.0


class SemanticMatcher:
    """Batch-encoded cosine similarity matcher using all-MiniLM-L6-v2 on CPU."""

    def __init__(
        self,
        reference_texts: list[tuple[str, str, str]],
        *,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        threshold: float = 0.55,
        batch_size: int = 64,
        enabled: bool = True,
    ):
        """reference_texts: list of (label, group_name, text_to_embed)."""
        self.reference_texts = [r for r in reference_texts if r[2].strip()]
        self.model_name = model_name
        self.threshold = threshold
        self.batch_size = max(1, batch_size)
        self.enabled = enabled
        self._model = None
        self._ref_embeddings: np.ndarray | None = None
        self._title_cache: dict[str, np.ndarray] = {}

    def _ensure_ready(self) -> bool:
        if not self.enabled or not self.reference_texts:
            return False
        if self._model is not None and self._ref_embeddings is not None:
            return True
        try:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name, device="cpu")
            texts = [r[2] for r in self.reference_texts]
            embs = self._model.encode(
                texts,
                batch_size=self.batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
                convert_to_numpy=True,
            )
            self._ref_embeddings = np.asarray(embs, dtype=np.float32)
            return True
        except Exception as exc:
            logger.warning(
                "Semantic model '%s' unavailable (%s: %s); semantic stage skipped",
                self.model_name,
                type(exc).__name__,
                exc,
            )
            self.enabled = False
            return False

    def match_batch(self, titles: list[str]) -> list[SemanticMatchHit]:
        """Compute semantic similarity for a batch of titles using cached embeddings where possible."""
        if not titles:
            return []
        if not self._ensure_ready() or self._ref_embeddings is None:
            return [SemanticMatchHit(matched=False) for _ in titles]

        uncached_indices: list[int] = []
        uncached_texts: list[str] = []
        for idx, t in enumerate(titles):
            clean = (t or "").strip()
            if clean and clean not in self._title_cache:
                uncached_indices.append(idx)
                uncached_texts.append(clean)

        if uncached_texts:
            total_uncached = len(uncached_texts)
            chunk_size = 1000
            for start in range(0, total_uncached, chunk_size):
                end = min(start + chunk_size, total_uncached)
                chunk_embs = self._model.encode(
                    uncached_texts[start:end],
                    batch_size=self.batch_size,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                    convert_to_numpy=True,
                )
                chunk_embs = np.asarray(chunk_embs, dtype=np.float32)
                for pos, orig_idx in enumerate(uncached_indices[start:end]):
                    self._title_cache[titles[orig_idx].strip()] = chunk_embs[pos]
                if total_uncached > chunk_size:
                    logger.info("Semantic AI progress: %d/%d candidate titles encoded", end, total_uncached)

        # Build matrix only for non-empty titles
        valid_positions = [i for i, t in enumerate(titles) if (t or "").strip()]
        hits = [SemanticMatchHit(matched=False) for _ in titles]
        if not valid_positions:
            return hits

        title_matrix = np.vstack([self._title_cache[titles[i].strip()] for i in valid_positions])
        sim_matrix = title_matrix @ self._ref_embeddings.T  # cosine similarity (normalized)

        for row_idx, orig_idx in enumerate(valid_positions):
            sims = sim_matrix[row_idx]
            best_ref_idx = int(np.argmax(sims))
            best_score = float(max(0.0, min(1.0, sims[best_ref_idx])))
            label, group, _ = self.reference_texts[best_ref_idx]
            hits[orig_idx] = SemanticMatchHit(
                matched=best_score >= self.threshold,
                matched_keyword=label,
                matched_group=group,
                score=round(best_score, 4),
            )
        return hits
