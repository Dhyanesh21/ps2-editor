"""Time phrases to spans (decision D27). Cases come from the brief and the prototype run."""

import pytest

from app.engine.models import Span
from app.parser.timeexpr import TimeParseError, parse, resolve

CASES: list[tuple[str, list[Span]]] = [
    # brief hard cases (p.4)
    ("Remove 0:30-0:40", [Span("range", 30000, 40000)]),
    ("add a caption at 5:00", [Span("point", 300000, 300000)]),
    ("cut 80 seconds", []),  # a bare duration with no position is not a time span
    ("caption at 80 seconds", [Span("point", 80000, 80000)]),
    ("caption at a minute twenty", [Span("point", 80000, 80000)]),
    ("remove the last 10 seconds", [Span("range", 10000, 0, "end")]),
    # worked example (p.3)
    ("Cut the first 30 seconds", [Span("range", 0, 30000)]),
    ("Speed up from 1:00 to 1:30 by 2x", [Span("range", 60000, 90000)]),
    # more phrasings
    ("cut between 2 minutes and 2 minutes 30 seconds", [Span("range", 120000, 150000)]),
    ("cut from one minute to one minute and a half", [Span("range", 60000, 90000)]),
    ("mute 1:05 to 1:07", [Span("range", 65000, 67000)]),
    ("keep only the first two and a half minutes", [Span("range", 0, 150000)]),
    ("remove everything after 3:10", [Span("range", 190000, -1)]),
    ("cut the final 15 sec", [Span("range", 15000, 0, "end")]),
    ("put a caption at 1:20 in the original", [Span("point", 80000, 80000, "start", "original")]),
    ("trim the first 1m20s", [Span("range", 0, 80000)]),
    ("make it red", []),
    ("speed up the last 10 seconds by 2x", [Span("range", 10000, 0, "end")]),
    (
        "cut 0:30-0:40 and add a caption at 1:00",
        [Span("range", 30000, 40000), Span("point", 60000, 60000)],
    ),
    ("remove everything after 90 sec", [Span("range", 90000, -1)]),
    ("cut from twenty five seconds to forty", [Span("range", 25000, 40000)]),
    ("cut from 1:01:05 to 1:02:00", [Span("range", 3665000, 3720000)]),
]


@pytest.mark.parametrize(("text", "want"), CASES, ids=[c[0] for c in CASES])
def test_parse_cases(text: str, want: list[Span]) -> None:
    assert parse(text) == want


def test_there_are_22_cases() -> None:
    assert len(CASES) == 22


def test_end_before_start_raises() -> None:
    with pytest.raises(TimeParseError):
        parse("cut from 2:00 to 1:00")


def test_original_basis_only_when_said() -> None:
    assert parse("caption at 1:20")[0].basis == "current"
    assert parse("caption at 1:20 in the original")[0].basis == "original"
    assert parse("caption at 1:20 original time")[0].basis == "original"


def test_resolve_end_anchor() -> None:
    assert resolve(Span("range", 10000, 0, "end"), 237000) == (227000, 237000)


def test_resolve_end_anchor_longer_than_video_starts_at_zero() -> None:
    assert resolve(Span("range", 500000, 0, "end"), 237000) == (0, 237000)


def test_resolve_to_the_end() -> None:
    assert resolve(Span("range", 190000, -1), 237000) == (190000, 237000)


def test_resolve_plain_range_is_unchanged() -> None:
    assert resolve(Span("range", 30000, 40000), 237000) == (30000, 40000)


def test_same_text_gives_one_answer() -> None:
    assert len({tuple(parse("from a minute twenty to 1:45")) for _ in range(100)}) == 1


def test_fractional_seconds_are_exact_and_round_half_up() -> None:
    # 0.0005 s is half a millisecond: half up gives 1, banker's rounding would give 0
    assert parse("caption at 0.0005 seconds") == [Span("point", 1, 1)]
    assert parse("caption at 1.5 seconds") == [Span("point", 1500, 1500)]
    assert parse("caption at 0:01.0015") == [Span("point", 1002, 1002)]
