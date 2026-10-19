"""Sentence embeddings for topic search (A2c): the adapter, the stored document, the shortlist.

Fixture: tests/fixtures/fake_transcript.py ('pricing' x3, 'cost' x1). The mock embedder is a
bag of words with the same synonym idea as MockDecider; the real one is all-MiniLM-L6-v2 on
onnxruntime (ADR-0011) and is only exercised when its model file is present.
"""

import math
from pathlib import Path

import pytest

from app.media.config import MediaSettings
from app.media.embed import (
    MockEmbedder,
    OnnxMiniLmEmbedder,
    embed_sentences,
    get_embedder,
    shortlist,
)
from tests.fixtures.fake_transcript import SENTENCES, VIEW

CURRENT = [(s.sentence_id, s.text) for s in VIEW.sentences]


def test_mock_vectors_are_unit_length_and_deterministic() -> None:
    first = MockEmbedder().embed(SENTENCES)
    again = MockEmbedder().embed(SENTENCES)
    assert first == again
    for vector in first:
        assert math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0, rel_tol=1e-9)


def test_the_stored_document_names_the_model_and_keeps_ids_and_text() -> None:
    document = embed_sentences(MockEmbedder(), CURRENT)
    assert document["model"] == MockEmbedder.model
    assert [(s["id"], s["text"]) for s in document["sentences"]] == CURRENT
    vector = document["sentences"][0]["vector"]
    assert all(round(v, 6) == v for v in vector)  # rounded so the JSON stays small


def test_pricing_shortlist_has_the_cost_sentence_and_the_three_pricing_ones() -> None:
    document = embed_sentences(MockEmbedder(), CURRENT)
    scores = shortlist(MockEmbedder(), document, "pricing", CURRENT)
    best = sorted(scores, key=lambda sid: -scores[sid])[:4]
    assert set(best) == {"s_0002", "s_0004", "s_0005", "s_0007"}
    assert scores["s_0005"] > scores["s_0001"]  # 'cost' beats 'hello and welcome'


def test_the_shortlist_keeps_only_the_top_k() -> None:
    document = embed_sentences(MockEmbedder(), CURRENT)
    assert len(shortlist(MockEmbedder(), document, "pricing", CURRENT)) <= 10
    assert len(shortlist(MockEmbedder(), document, "pricing", CURRENT, top_k=2)) == 2


def test_a_sentence_whose_text_changed_since_intake_is_not_scored() -> None:
    document = embed_sentences(MockEmbedder(), CURRENT)
    now = [(sid, "something else" if sid == "s_0005" else text) for sid, text in CURRENT]
    assert "s_0005" not in shortlist(MockEmbedder(), document, "pricing", now)


def test_empty_setting_without_a_model_file_is_the_mock(tmp_path: Path) -> None:
    settings = MediaSettings(embedder="", embed_model_dir=str(tmp_path / "missing"))
    assert isinstance(get_embedder(settings), MockEmbedder)


def test_onnx_without_a_model_file_is_a_config_error(tmp_path: Path) -> None:
    settings = MediaSettings(embedder="onnx", embed_model_dir=str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="model"):
        get_embedder(settings)


def test_an_unknown_embedder_is_a_config_error() -> None:
    with pytest.raises(ValueError, match="EMBEDDER"):
        get_embedder(MediaSettings(embedder="word2vec"))


def test_minilm_puts_cost_near_pricing() -> None:
    """Only where the model file is baked in (the Docker image), never downloads."""
    pytest.importorskip("onnxruntime")
    model_dir = Path(MediaSettings().embed_model_dir)
    if not (model_dir / "model.onnx").exists():
        pytest.skip("all-MiniLM-L6-v2 ONNX model not present on this machine")
    embedder = OnnxMiniLmEmbedder(model_dir)
    document = embed_sentences(embedder, CURRENT)
    scores = shortlist(embedder, document, "pricing", CURRENT)
    assert scores["s_0005"] > scores["s_0001"]
    assert scores["s_0005"] > scores["s_0006"]  # 'cost' beats 'setup steps'
