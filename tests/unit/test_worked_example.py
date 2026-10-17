"""The brief's worked example, steps 1-7 (M2, M4, M6).

Expected values are the strings `python prototypes/replay_demo.py` prints for the same edits:
a 5:00 video at 30 fps, one caption, two cuts, a 2x range, then restore, undo and a restyle.
"""

from fractions import Fraction

import pytest

from app.engine.hashing import timeline_hash
from app.engine.history import History, add_group, enabled_groups, restore, undo
from app.engine.models import (
    Anchor,
    OpCaption,
    OpCut,
    OpSpeed,
    OpStyle,
    Provenance,
    Rational,
    Source,
    Style,
    Timeline,
)
from app.engine.replay import replay
from app.engine.timemap import output_to_source, source_to_output
from tests.fixtures.schema import assert_valid_timeline

WORDS = {
    "w_0118": (42010, 42390),
    "w_0119": (42390, 42600),
    "w_0120": (42600, 42800),
    "w_0121": (42800, 44390),
}
SOURCE = Source(
    source_id="src_9b1c",
    sha256="9b1c" + "0" * 60,
    duration_ms=300_000,
    fps=Rational(num=30, den=1),
    width=1920,
    height=1080,
    has_audio=True,
    vfr_normalised=False,
)

# What each step should look like: (src_in_ms, src_out_ms, speed, out_in, out_out) per segment,
# (status, colour, caption in, caption out), length as m:ss.ss and in ms, applied groups.
Segs = list[tuple[int, int, int, str, str]]
STEP_1: Segs = [(0, 300_000, 1, "0:00.00", "5:00.00")]
STEP_2: Segs = [(30_000, 300_000, 1, "0:00.00", "4:30.00")]
STEP_3: Segs = [
    (30_000, 160_000, 1, "0:00.00", "2:10.00"),
    (178_000, 300_000, 1, "2:10.00", "4:12.00"),
]
STEP_4: Segs = [
    (30_000, 90_000, 1, "0:00.00", "1:00.00"),
    (90_000, 120_000, 2, "1:00.00", "1:15.00"),
    (120_000, 160_000, 1, "1:15.00", "1:55.00"),
    (178_000, 300_000, 1, "1:55.00", "3:57.00"),
]
STEP_5: Segs = [
    (0, 90_000, 1, "0:00.00", "1:30.00"),
    (90_000, 120_000, 2, "1:30.00", "1:45.00"),
    (120_000, 160_000, 1, "1:45.00", "2:25.00"),
    (178_000, 300_000, 1, "2:25.00", "4:27.00"),
]
EARLY = ("0:12.00", "0:14.40")
ORIGINAL = ("0:42.00", "0:44.40")
G = ["g_0001", "g_0002", "g_0003", "g_0004"]
EXPECTED = [
    # segments, (colour, caption in, out), length text, length ms, applied groups
    (STEP_1, ("white", *ORIGINAL), "5:00.00", 300_000, G[:1]),
    (STEP_2, ("white", *EARLY), "4:30.00", 270_000, G[:2]),
    (STEP_3, ("white", *EARLY), "4:12.00", 252_000, G[:3]),
    (STEP_4, ("white", *EARLY), "3:57.00", 237_000, G),
    (STEP_5, ("white", *ORIGINAL), "4:27.00", 267_000, ["g_0001", "g_0003", "g_0004"]),
    (STEP_4, ("white", *EARLY), "3:57.00", 237_000, G),
    (STEP_4, ("red", *EARLY), "3:57.00", 237_000, [*G, "g_0005"]),
]


def _fmt(frames: int) -> str:
    """Frames at 30 fps as m:ss.ss, integers only (every number in this example divides exactly)."""
    hundredths, rest = divmod(frames * 100, 30)
    assert rest == 0
    return f"{hundredths // 6000}:{hundredths % 6000 // 100:02d}.{hundredths % 100:02d}"


def _why(text: str) -> Provenance:
    return Provenance(instruction=text)


def _replay(history: History) -> Timeline:
    timeline = replay(SOURCE, "a7e2" + "0" * 60, WORDS, list(WORDS), enabled_groups(history))
    assert_valid_timeline(timeline)
    return timeline


def _cut_first_30_seconds() -> OpCut:
    return OpCut(src_ms=(0, 30_000), why=_why("Cut the first 30 seconds"))


@pytest.fixture(scope="module")
def timelines() -> list[Timeline]:
    """Steps 1-7, each replayed from the history as it stands after that step."""
    history = History()
    steps: list[Timeline] = []

    def done(h: History) -> History:
        steps.append(_replay(h))
        return h

    text = "Add a caption 'Welcome!' when I say welcome to the channel"
    caption = OpCaption(
        caption_id="cap_0001",
        anchor=Anchor(first_word="w_0118", last_word="w_0121"),
        text="Welcome!",
        style=Style(color="white", size="m"),
        why=_why(text),
    )
    history = done(add_group(history, text, [caption]))
    text = "Cut the first 30 seconds"
    history = done(add_group(history, text, [OpCut(src_ms=(0, 30_000), why=_why(text))]))
    text = "Remove the part about pricing (answer: the second one)"
    history = done(add_group(history, text, [OpCut(src_ms=(160_000, 178_000), why=_why(text))]))
    text = "Speed up from 1:00 to 1:30 by 2x"
    speed = OpSpeed(src_ms=(90_000, 120_000), num=2, den=1, why=_why(text))
    history = done(add_group(history, text, [speed]))
    history = done(restore(history, "g_0002"))  # step 5: put the intro back
    history = done(undo(history))  # step 6: reverses step 5 only
    text = "Make that caption red"
    restyle = OpStyle(caption_id="cap_0001", style=Style(color="red"), why=_why(text))
    done(add_group(history, text, [restyle]))
    return steps


@pytest.mark.parametrize("step", range(1, 8))
def test_each_step_matches_the_prototype(step: int, timelines: list[Timeline]) -> None:
    segments, caption, length, length_ms, applied = EXPECTED[step - 1]
    timeline = timelines[step - 1]
    assert [
        (
            s.src_in_ms,
            s.src_out_ms,
            Fraction(s.speed.num, s.speed.den),
            _fmt(s.out_in_frame),
            _fmt(s.out_out_frame),
        )
        for s in timeline.segments
    ] == [(a, b, Fraction(c), d, e) for a, b, c, d, e in segments]
    shown = timeline.captions[0]
    assert (shown.status, shown.style.color) == ("shown", caption[0])
    assert (
        _fmt(shown.out_in_frame or 0),
        _fmt(shown.out_out_frame or 0),
    ) == caption[1:]
    assert (_fmt(timeline.duration.out_frames), timeline.duration.ms) == (length, length_ms)
    assert timeline.applied_groups == applied
    assert timeline.time_policy == "current_output"


def test_undo_gives_back_exactly_the_timeline_from_before_the_restore(
    timelines: list[Timeline],
) -> None:
    assert timeline_hash(timelines[5]) == timeline_hash(timelines[3])
    assert timeline_hash(timelines[4]) != timeline_hash(timelines[3])


def test_restyling_the_caption_changes_the_hash_and_nothing_else(
    timelines: list[Timeline],
) -> None:
    assert timeline_hash(timelines[6]) != timeline_hash(timelines[5])
    assert timelines[6].segments == timelines[5].segments


def test_replaying_the_same_groups_twice_gives_the_same_hash() -> None:
    history = add_group(History(), "Cut the first 30 seconds", [_cut_first_30_seconds()])
    assert timeline_hash(_replay(history)) == timeline_hash(_replay(history))


def test_pricing_mentions_move_from_original_to_current_time(timelines: list[Timeline]) -> None:
    after_the_intro_cut = timelines[1]
    # original 1:35, 2:40, 3:45 are current 1:05, 2:10, 3:15 once the first 30 s are gone
    assert [source_to_output(ms, after_the_intro_cut) for ms in (95_000, 160_000, 225_000)] == [
        [65_000],
        [130_000],
        [195_000],
    ]


def test_current_time_one_to_one_thirty_is_original_one_thirty_to_two(
    timelines: list[Timeline],
) -> None:
    after_the_pricing_cut = timelines[2]
    assert output_to_source(60_000, after_the_pricing_cut) == 90_000
    assert output_to_source(90_000, after_the_pricing_cut) == 120_000
