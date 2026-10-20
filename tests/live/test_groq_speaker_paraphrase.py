"""ONE live check for 7.6 (A4), NOT a graded session: the REAL Groq parser and the REAL MiniLM
embedder on the REAL AMI ES2002a words, with a paraphrase of the targeting instruction.

Andrew (speaker_1, the guest) talks about his family's beagle at 174-243 s. The paraphrase says
"pet dog": Andrew never says dog, animal or favourite near it, so only meaning search can find
his lines, while the host (speaker_2) says "dog" all through her own story at 354-440 s, which
must stay.

Skipped unless LIVE=1 and GROQ_API_KEY is set (make test blanks the key, so it never runs
there). Run inside the api container, where the model is (/models/all-MiniLM-L6-v2):

    docker compose exec -e LIVE=1 api pytest tests/live -m live -s

What it saw is written to results/live/7_6_groq_paraphrase.json (git-ignored) for the testpack
note, pass or fail. The key is read from the environment only and never written anywhere.
"""

import json
import os
from pathlib import Path

import pytest

from app.decider import MockDecider
from app.engine.apply import Deps, SessionState, apply_instruction
from app.engine.history import History
from app.engine.models import Answer, OpCut, Rational, Source
from app.media.config import MediaSettings
from app.media.embed import MockEmbedder, embed_sentences, get_embedder, shortlist
from app.parser.config import LlmSettings
from app.parser.llm import GroqParser, get_parser
from app.parser.router import route
from app.parser.timeexpr import parse
from tests.fixtures.real_views import view_from_deepgram

pytestmark = pytest.mark.live

PARAPHRASE = "Cut out whatever the guest said about his family's pet dog"
ROLES = "Speaker 2 is the host and speaker 1 is the guest"
NOTE = Path(os.environ.get("LIVE_NOTE", "results/live/7_6_groq_paraphrase.json"))
HOST_DOG = (354_000, 440_000)  # the host's own dog story: none of her words may be cut


def _ami_source() -> Source:
    return Source(
        source_id="src_ami_es2002a",
        sha256="ab" * 32,
        duration_ms=1_248_280,
        fps=Rational(num=25, den=1),
        width=352,
        height=288,
        has_audio=True,
        vfr_normalised=False,
    )


@pytest.mark.skipif(
    os.environ.get("LIVE") != "1" or not os.environ.get("GROQ_API_KEY"),
    reason="live only: LIVE=1 and GROQ_API_KEY",
)
def test_a_paraphrase_still_targets_only_the_guest_and_asks_about_the_lead_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser = get_parser(LlmSettings())  # no cache: every run asks the model
    assert isinstance(parser, GroqParser), "LLM_PROVIDER must be groq (or empty with a key)"
    # tests/conftest.py makes every test use the mock embedder unless it asks: this one asks,
    # and fails (no model file) rather than quietly scoring with the bag of words
    monkeypatch.setenv("EMBEDDER", "onnx")
    embedder = get_embedder(MediaSettings())
    assert not isinstance(embedder, MockEmbedder)

    view = view_from_deepgram("deepgram_ami_es2002a.json")
    current = [(s.sentence_id, s.text) for s in view.sentences]
    stored = embed_sentences(embedder, current)
    deps = Deps(
        route=route,
        parser=parser,
        decider=MockDecider(),
        parse_time=parse,
        topic_scores=lambda q: shortlist(embedder, stored, q, current, top_k=len(current)),
    )
    state = SessionState(
        source=_ami_source(),
        transcript_sha256=view.sha256,
        view=view,
        history=History(),
        pending=None,
    )
    seen: dict[str, object] = {"instruction": PARAPHRASE, "model": LlmSettings().llm_model}

    def say(text: str) -> Answer:
        nonlocal state
        answer, state = apply_instruction(state, text, deps)
        seen.setdefault("steps", []).append(  # type: ignore[union-attr]
            {"sent": text, "answer": answer.model_dump(mode="json")}
        )
        return answer

    try:
        assert say(ROLES).status == "applied"
        asked = say(PARAPHRASE)
        assert state.pending is not None
        seen["parse"] = state.pending.parse.model_dump(mode="json")
        assert asked.status == "needs_clarification", asked.summary
        assert asked.question is not None
        ids = [o.option_id for o in asked.question.options]
        assert ids == ["o_guest_only", "o_with_lead_in"], ids  # the host's lead-in is asked about

        done = say("Only the guest's lines")
        assert done.status == "applied", done.summary
        pieces = [op.src_ms for op in done.ops if isinstance(op, OpCut)]
        cut_words = [w for w in view.words for a, b in pieces if w.start_ms < b and a < w.end_ms]
        seen["cut_words"] = " ".join(w.text for w in cut_words)
        assert {w.speaker for w in cut_words} == {"speaker_1"}  # the guest's lines only
        # the host's own dog story stays: none of HER words in 354-440 s is cut (the guest's
        # remarks inside that window, "see a dog in there.", are his lines and may go)
        story = [
            w
            for w in view.words
            if w.speaker == "speaker_2" and HOST_DOG[0] <= w.start_ms < HOST_DOG[1]
        ]
        assert story and not [
            w for w in story for a, b in pieces if w.start_ms < b and a < w.end_ms
        ]
        seen["passed"] = True
    except AssertionError as error:
        seen["passed"] = False
        seen["failure"] = str(error)
        raise
    finally:
        NOTE.parent.mkdir(parents=True, exist_ok=True)
        NOTE.write_text(json.dumps(seen, indent=2, sort_keys=True) + "\n")
