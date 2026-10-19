"""Sentence embeddings for topic search (A2c, ADR-0011).

Intake embeds every sentence once (`embed_sentences`) and keeps the vectors in the transcript
row. A topic instruction embeds only the query and `shortlist` returns the top sentences by
cosine similarity: a Mapping the resolver reads, so the engine never sees a model.

Two adapters, chosen by EMBEDDER: `onnx` (all-MiniLM-L6-v2 on onnxruntime, no torch) and `mock`
(a bag of words with a synonym list, no files). Empty means onnx when the model file is there.
"""

import hashlib
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from app.media.config import MediaSettings

TOP_K = 10  # sentences shown to the user at most, per topic
_DIGITS = 6  # vectors are rounded so a transcript row stays small


class Embedder(Protocol):
    model: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One unit-length vector per text."""
        ...


def _unit(vector: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else [0.0] * len(vector)


# ---------------- mock ----------------
_STOP = {"a", "an", "and", "the", "is", "are", "our", "we", "to", "for", "of", "you", "it"}
_SYNONYMS = [
    {"price", "prices", "pricing", "cost", "costs", "fee", "fees", "charge", "pay"},
    {"intro", "introduction", "opening", "beginning"},
    {"outro", "ending", "conclusion", "closing"},
]
_CANON = {word: min(group) for group in _SYNONYMS for word in group}
_DIMS = 64


class MockEmbedder:
    """Words hashed into 64 buckets; synonyms share one bucket. Deterministic, no files."""

    model = "mock-bow-1"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vector = [0.0] * _DIMS
            for word in re.findall(r"[a-z0-9']+", text.lower()):
                if word in _STOP:
                    continue
                token = _CANON.get(word, word)
                vector[int(hashlib.sha256(token.encode()).hexdigest(), 16) % _DIMS] += 1.0
            out.append(_unit(vector))
        return out


# ---------------- all-MiniLM-L6-v2 on onnxruntime ----------------
class OnnxMiniLmEmbedder:
    """The sentence-transformers model, run without torch: tokenize, run, mean-pool, normalise."""

    model = "all-MiniLM-L6-v2"

    def __init__(self, model_dir: Path) -> None:
        import onnxruntime
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self._tokenizer.enable_padding()
        self._tokenizer.enable_truncation(max_length=256)  # what the model was trained with
        self._session = onnxruntime.InferenceSession(
            str(model_dir / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        import numpy as np

        if not texts:
            return []
        encoded = self._tokenizer.encode_batch(list(texts))
        feed: dict[str, Any] = {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.array([e.type_ids for e in encoded], dtype=np.int64),
        }
        hidden = self._session.run(None, {k: v for k, v in feed.items() if k in self._inputs})[0]
        mask = feed["attention_mask"][..., None].astype(np.float32)
        pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        return [_unit([float(v) for v in row]) for row in pooled]


def get_embedder(settings: MediaSettings) -> Embedder:
    model_dir = Path(settings.embed_model_dir)
    present = (model_dir / "model.onnx").exists()
    provider = settings.embedder.strip().lower() or ("onnx" if present else "mock")
    if provider == "mock":
        return MockEmbedder()
    if provider == "onnx":
        if not present:
            raise ValueError(f"EMBEDDER=onnx but there is no model at {model_dir / 'model.onnx'}")
        return OnnxMiniLmEmbedder(model_dir)
    raise ValueError(f"unknown EMBEDDER {provider!r}; use 'mock' or 'onnx'")


# ---------------- stored vectors and the shortlist ----------------
def embed_sentences(embedder: Embedder, sentences: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """(sentence_id, text) pairs -> the JSON kept in the transcript row."""
    vectors = embedder.embed([text for _, text in sentences])
    return {
        "model": embedder.model,
        "sentences": [
            {"id": sid, "text": text, "vector": [round(v, _DIGITS) for v in vector]}
            for (sid, text), vector in zip(sentences, vectors, strict=True)
        ],
    }


def shortlist(
    embedder: Embedder,
    document: dict[str, Any],
    query: str,
    current: Sequence[tuple[str, str]],
    top_k: int = TOP_K,
) -> dict[str, float]:
    """The `top_k` sentences most like `query`, as sentence_id -> cosine similarity.

    Only sentences whose text is still what was embedded count: if segmentation changed since
    intake, a stale vector is skipped instead of scoring the wrong words.
    """
    now = dict(current)
    stored = [s for s in document["sentences"] if now.get(s["id"]) == s["text"]]
    (q,) = embedder.embed([query])
    scored = [(sum(a * b for a, b in zip(q, s["vector"], strict=True)), s["id"]) for s in stored]
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return {sid: round(score, 4) for score, sid in scored[:top_k]}
