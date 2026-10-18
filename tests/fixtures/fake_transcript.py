"""A 40-word fake transcript for the resolver tests: 60 s, 8 sentences of 5 words.

Word n (1-based) starts at (n - 1) * 1500 ms and lasts 1000 ms, so every edge is a multiple of
500 ms and lands exactly on a frame at 30 fps. 'pricing' appears 3 times, 'cost' once.

  s_0001 w01-05   0.0-7.0   hello and welcome to everyone
  s_0002 w06-10   7.5-14.5  our pricing is very simple
  s_0003 w11-15  15.0-22.0  we build tools for teams
  s_0004 w16-20  22.5-29.5  the pricing for teams scales
  s_0005 w21-25  30.0-37.0  cost is lower than rivals
  s_0006 w26-30  37.5-44.5  today we explain setup steps
  s_0007 w31-35  45.0-52.0  our final pricing is fixed
  s_0008 w36-40  52.5-59.5  thanks for watching see you
"""

from collections.abc import Sequence
from fractions import Fraction

from app.engine.history import History, add_group, enabled_groups
from app.engine.models import (
    Anchor,
    OpCaption,
    OpCut,
    Operation,
    OpSpeed,
    Provenance,
    Rational,
    SentenceView,
    Source,
    Style,
    Timeline,
    TranscriptView,
    WordView,
)
from app.engine.replay import replay

SENTENCES = [
    "hello and welcome to everyone",
    "our pricing is very simple",
    "we build tools for teams",
    "the pricing for teams scales",
    "cost is lower than rivals",
    "today we explain setup steps",
    "our final pricing is fixed",
    "thanks for watching see you",
]
DURATION_MS = 60_000


def wid(n: int) -> str:
    return f"w_{n:04d}"


def make_view() -> TranscriptView:
    words: list[WordView] = []
    sentences: list[SentenceView] = []
    for s_index, text in enumerate(SENTENCES):
        first = s_index * 5 + 1
        for offset, token in enumerate(text.split()):
            n = first + offset
            words.append(
                WordView(
                    word_id=wid(n),
                    text=token,
                    start_ms=(n - 1) * 1500,
                    end_ms=(n - 1) * 1500 + 1000,
                    speaker="speaker_1",
                )
            )
        sentences.append(
            SentenceView(
                sentence_id=f"s_{s_index + 1:04d}",
                first_word=wid(first),
                last_word=wid(first + 4),
                start_ms=(first - 1) * 1500,
                end_ms=(first + 3) * 1500 + 1000,
                text=text,
            )
        )
    return TranscriptView(sha256="ab" * 32, words=tuple(words), sentences=tuple(sentences))


VIEW = make_view()


def source(fps: Fraction = Fraction(30)) -> Source:
    return Source(
        source_id="src_fake",
        sha256="cd" * 32,
        duration_ms=DURATION_MS,
        fps=Rational(num=fps.numerator, den=fps.denominator),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )


def why(instruction: str = "test") -> Provenance:
    return Provenance(instruction=instruction)


def cut(start: int, end: int) -> OpCut:
    return OpCut(src_ms=(start, end), why=why())


def speed(start: int, end: int, num: int, den: int = 1) -> OpSpeed:
    return OpSpeed(src_ms=(start, end), num=num, den=den, why=why())


def caption(n: int, first: int, last: int, text: str, style: Style | None = None) -> OpCaption:
    return OpCaption(
        caption_id=f"cap_{n:04d}",
        anchor=Anchor(first_word=wid(first), last_word=wid(last)),
        text=text,
        style=style or Style(),
        why=why(),
    )


def history_of(*groups: Sequence[Operation]) -> History:
    """One edit group per argument, oldest first, instructions 'edit 1', 'edit 2', ..."""
    history = History()
    for number, ops in enumerate(groups, start=1):
        history = add_group(history, f"edit {number}", ops)
    return history


def timeline_of(history: History, fps: Fraction = Fraction(30)) -> Timeline:
    words = {w.word_id: (w.start_ms, w.end_ms) for w in VIEW.words}
    order = [w.word_id for w in VIEW.words]
    return replay(source(fps), VIEW.sha256, words, order, enabled_groups(history))
