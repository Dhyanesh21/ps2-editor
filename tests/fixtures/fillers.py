"""A 20-word, 13.5 s transcript for filler and pause tests (7.2, 7.3), 30 fps.

Every edge is a multiple of 100 ms (3 frames), so it lands exactly on a frame, except the
10 ms 'er' (w17), which is shorter than one frame.

  s_0001 w01-03   Um, hello everyone.          'Um,' is a sure filler
         pause 1.5-4.5 s (3.0 s)
  s_0002 w04-06   I like tea.                   'like' means something: never offered
  s_0003 w07-11   uh, it was, like, fast.       'uh,' sure; 'like,' ambiguous (MockDecider: yes)
         pause 7.5-9.0 s (1.5 s)
  s_0004 w12-14   Er, you know.                 'Er,' sure; 'you know.' ambiguous (yes)
         pause 9.3-9.9 s (0.6 s), between 'Er,' and 'you': cutting 'Er,' joins it to the 1.5 s one
  s_0005 w15-16   uh, damn.                     'uh,' ends exactly where 'damn.' starts
  s_0006 w17-20   er thanks for watching.       'er' is 10 ms: under one frame
"""

from collections.abc import Sequence
from fractions import Fraction

from app.engine.history import History, add_group, enabled_groups
from app.engine.models import (
    Anchor,
    Operation,
    OpMute,
    OpProtect,
    Provenance,
    Rational,
    SentenceView,
    Source,
    Timeline,
    TranscriptView,
    WordView,
)
from app.engine.replay import replay

DURATION_MS = 13_500

# (text, start_ms, end_ms), word n is WORDS[n - 1]
WORDS = [
    ("Um,", 0, 400),
    ("hello", 500, 900),
    ("everyone.", 1000, 1500),
    ("I", 4500, 4700),
    ("like", 4700, 5000),
    ("tea.", 5000, 5500),
    ("uh,", 5600, 6000),
    ("it", 6000, 6200),
    ("was,", 6200, 6500),
    ("like,", 6600, 6900),
    ("fast.", 7000, 7500),
    ("Er,", 9000, 9300),
    ("you", 9900, 10100),
    ("know.", 10100, 10500),
    ("uh,", 10600, 10900),
    ("damn.", 10900, 11400),
    ("er", 11500, 11510),
    ("thanks", 11600, 12000),
    ("for", 12000, 12200),
    ("watching.", 12200, 12800),
]
SENTENCES = [(1, 3), (4, 6), (7, 11), (12, 14), (15, 16), (17, 20)]

UM, LIKE_TEA, UH_1, LIKE_FILLER, ER, YOU, KNOW, UH_BLEEP, DAMN, ER_SHORT = (
    1, 5, 7, 10, 12, 13, 14, 15, 16, 17,
)  # fmt: skip


def wid(n: int) -> str:
    return f"w_{n:04d}"


def make_view() -> TranscriptView:
    words = tuple(
        WordView(word_id=wid(n), text=text, start_ms=start, end_ms=end, speaker="speaker_1")
        for n, (text, start, end) in enumerate(WORDS, start=1)
    )
    sentences = tuple(
        SentenceView(
            sentence_id=f"s_{i:04d}",
            first_word=wid(first),
            last_word=wid(last),
            start_ms=WORDS[first - 1][1],
            end_ms=WORDS[last - 1][2],
            text=" ".join(text for text, _, _ in WORDS[first - 1 : last]),
        )
        for i, (first, last) in enumerate(SENTENCES, start=1)
    )
    return TranscriptView(sha256="ef" * 32, words=words, sentences=sentences)


VIEW = make_view()


def source(fps: Fraction = Fraction(30)) -> Source:
    return Source(
        source_id="src_fillers",
        sha256="12" * 32,
        duration_ms=DURATION_MS,
        fps=Rational(num=fps.numerator, den=fps.denominator),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )


def why(instruction: str = "test") -> Provenance:
    return Provenance(instruction=instruction)


def bleep(first: int, last: int | None = None) -> OpMute:
    return OpMute(
        op="bleep", anchor=Anchor(first_word=wid(first), last_word=wid(last or first)), why=why()
    )


def protect(start: int, end: int) -> OpProtect:
    return OpProtect(src_ms=(start, end), why=why())


def history_of(*groups: Sequence[Operation]) -> History:
    history = History()
    for number, ops in enumerate(groups, start=1):
        history = add_group(history, f"edit {number}", ops)
    return history


def timeline_of(history: History, fps: Fraction = Fraction(30)) -> Timeline:
    words = {w.word_id: (w.start_ms, w.end_ms) for w in VIEW.words}
    order = [w.word_id for w in VIEW.words]
    return replay(source(fps), VIEW.sha256, words, order, enabled_groups(history))
