"""Replay (M2, M6): mute, bleep and music reach the Timeline, anchored to words.

Expected frames are worked out by hand: 30 fps, so a word at 2000-3000 ms is frames 60-90.
"""

from app.engine.hashing import timeline_hash
from app.engine.models import (
    Anchor,
    AnchorPlacement,
    Duck,
    EditGroup,
    OpCut,
    Operation,
    OpMusic,
    OpMute,
    OpProtect,
    OpReorder,
    OpSpeed,
    Provenance,
    Rational,
    Source,
    Timeline,
    WholeVideoPlacement,
    WordAnchor,
)
from app.engine.replay import replay
from tests.fixtures.schema import assert_valid_timeline

WHY = Provenance(instruction="test")
SHA = "c" * 64
WORDS = {
    "w_0001": (0, 1000),
    "w_0002": (1000, 2000),
    "w_0003": (2000, 3000),
    "w_0004": (3000, 4000),
}


def _source() -> Source:
    return Source(
        source_id="src_test",
        sha256="b" * 64,
        duration_ms=300_000,
        fps=Rational(num=30, den=1),
        width=1920,
        height=1080,
        has_audio=True,
        vfr_normalised=False,
    )


def _group(seq: int, *ops: Operation, enabled: bool = True) -> EditGroup:
    return EditGroup(
        group_id=f"g_{seq:04d}", seq=seq, instruction=f"step {seq}", enabled=enabled, ops=list(ops)
    )


def _run(*groups: EditGroup) -> Timeline:
    timeline = replay(_source(), "a" * 64, WORDS, list(WORDS), list(groups))
    assert_valid_timeline(timeline)
    return timeline


def _cut(start: int, end: int) -> OpCut:
    return OpCut(src_ms=(start, end), why=WHY)


def _fx(kind: str, first: str, last: str | None = None) -> OpMute:
    return OpMute(
        op=kind,  # type: ignore[arg-type]
        anchor=Anchor(first_word=first, last_word=last or first),
        why=WHY,
    )


def _spans(timeline: Timeline) -> list[list[tuple[int, int]]]:
    return [
        [(s.out_in_frame, s.out_out_frame) for s in e.out_spans] for e in timeline.audio_effects
    ]


def _music(**kwargs: object) -> OpMusic:
    fields: dict[str, object] = {
        "asset_sha256": SHA,
        "generated_seed": 7,
        "placement": "whole_video",
        "gain_db": -12.0,
        "duck_db": -10.0,
        "why": WHY,
    }
    fields.update(kwargs)
    return OpMusic(**fields)  # type: ignore[arg-type]


def test_no_effect_ops_leave_the_lists_empty() -> None:
    timeline = _run(_group(1, _cut(0, 1000)))
    assert timeline.audio_effects == [] and timeline.music == []


def test_a_bleep_covers_its_words_output_frames() -> None:
    timeline = _run(_group(1, _fx("bleep", "w_0003")))
    [effect] = timeline.audio_effects
    assert (effect.kind, effect.group_id) == ("bleep", "g_0001")
    assert effect.anchor == WordAnchor(first_word="w_0003", last_word="w_0003")
    assert _spans(timeline) == [[(60, 90)]]


def test_a_mute_is_a_mute() -> None:
    timeline = _run(_group(1, _fx("mute", "w_0002", "w_0003")))
    assert [e.kind for e in timeline.audio_effects] == ["mute"]
    assert _spans(timeline) == [[(30, 90)]]  # two touching words are one span


def test_a_cut_before_the_word_moves_the_span_with_it() -> None:
    timeline = _run(_group(1, _fx("bleep", "w_0003")), _group(2, _cut(0, 1000)))
    assert _spans(timeline) == [[(30, 60)]]


def test_a_bleep_on_a_cut_word_stays_in_the_timeline_with_no_span() -> None:
    timeline = _run(_group(1, _fx("bleep", "w_0003")), _group(2, _cut(2000, 3000)))
    [effect] = timeline.audio_effects
    assert effect.out_spans == []


def test_a_range_with_a_cut_word_keeps_spans_for_the_surviving_words_only() -> None:
    timeline = _run(_group(1, _fx("mute", "w_0001", "w_0003")), _group(2, _cut(1000, 2000)))
    # w_0001 is frames 0-30 and w_0003 follows it after the cut, so they touch: one span
    assert _spans(timeline) == [[(0, 60)]]
    timeline = _run(
        _group(1, _fx("mute", "w_0001", "w_0004")),
        _group(2, _cut(1000, 2000)),
        _group(3, _cut(3000, 4000)),
    )
    assert _spans(timeline) == [[(0, 60)]]  # w_0002 and w_0004 are gone, w_0001 + w_0003 remain


def test_runs_that_do_not_touch_stay_separate_spans() -> None:
    # w_0001..w_0003 are muted, then w_0002 is moved to the end: output is w1 w3 w4 w2
    move = OpReorder(
        block=Anchor(first_word="w_0002", last_word="w_0002"), after_word="w_0004", why=WHY
    )
    timeline = _run(_group(1, _fx("mute", "w_0001", "w_0003")), _group(2, move))
    assert _spans(timeline) == [[(0, 60), (90, 120)]]  # w4 sits between them and is not muted


def test_words_that_touch_after_a_cut_are_one_span() -> None:
    timeline = _run(_group(1, _fx("mute", "w_0001", "w_0004")), _group(2, _cut(1000, 3000)))
    assert _spans(timeline) == [[(0, 60)]]  # w_0001 then w_0004, joined: no dip between them


def test_a_span_inside_a_2x_segment_is_half_as_long() -> None:
    timeline = _run(
        _group(1, OpSpeed(src_ms=(0, 4000), num=2, den=1, why=WHY)),
        _group(2, _fx("bleep", "w_0003")),
    )
    assert _spans(timeline) == [[(30, 45)]]


def test_a_reorder_carries_the_effect_with_its_word() -> None:
    move = OpReorder(
        block=Anchor(first_word="w_0003", last_word="w_0003"), after_word=None, why=WHY
    )
    timeline = _run(_group(1, _fx("bleep", "w_0003")), _group(2, move))
    assert _spans(timeline) == [[(0, 30)]]


def test_undo_removes_the_effect_and_restore_brings_back_the_same_timeline() -> None:
    on = _run(_group(1, _fx("bleep", "w_0003")))
    off = _run(_group(1, _fx("bleep", "w_0003"), enabled=False))
    again = _run(_group(1, _fx("bleep", "w_0003")))
    assert off.audio_effects == []
    assert timeline_hash(on) == timeline_hash(again) and timeline_hash(on) != timeline_hash(off)


def test_effect_ids_do_not_change_when_an_earlier_group_is_toggled() -> None:
    both = _run(_group(1, _fx("mute", "w_0001")), _group(2, _fx("bleep", "w_0003")))
    later_only = _run(
        _group(1, _fx("mute", "w_0001"), enabled=False), _group(2, _fx("bleep", "w_0003"))
    )
    assert [e.effect_id for e in both.audio_effects] == ["fx_0001_1", "fx_0002_1"]
    assert [e.effect_id for e in later_only.audio_effects] == ["fx_0002_1"]


def test_two_effects_in_one_group_get_distinct_ids() -> None:
    timeline = _run(_group(1, _fx("mute", "w_0001"), _fx("bleep", "w_0003")))
    assert [e.effect_id for e in timeline.audio_effects] == ["fx_0001_1", "fx_0001_2"]


def test_spans_stay_inside_the_output() -> None:
    timeline = _run(
        _group(1, _fx("bleep", "w_0004")), _group(2, _cut(0, 1500)), _group(3, _cut(3500, 9000))
    )
    for spans in _spans(timeline):
        for start, end in spans:
            assert 0 <= start < end <= timeline.duration.out_frames


def test_replay_is_deterministic_with_effects() -> None:
    groups = (_group(1, _fx("bleep", "w_0003")), _group(2, _music()))
    assert timeline_hash(_run(*groups)) == timeline_hash(_run(*groups))


def test_protect_pause_changes_nothing_in_the_timeline() -> None:
    plain = _run(_group(1, _cut(0, 1000)))
    with_protect = _run(
        _group(1, _cut(0, 1000)), _group(2, OpProtect(src_ms=(2000, 2500), why=WHY))
    )
    assert plain.segments == with_protect.segments
    assert with_protect.audio_effects == [] and with_protect.music == []


def test_whole_video_music_is_in_the_timeline() -> None:
    timeline = _run(_group(2, _music()))
    [music] = timeline.music
    assert (music.music_id, music.group_id) == ("mu_0002_1", "g_0002")
    assert music.placement == WholeVideoPlacement(whole_video=True)
    assert music.gain_db == -12.0
    assert music.duck == Duck(enabled=True, depth_db=-10.0)
    assert music.asset.sha256 == SHA
    assert music.asset.uri == f"asset:{SHA}"
    assert music.asset.ai_generated is True
    assert music.asset.licence == "generated by this system"


def test_uploaded_music_is_not_ai_generated_and_its_licence_is_not_declared() -> None:
    [music] = _run(_group(1, _music(generated_seed=None))).music
    assert music.asset.ai_generated is False
    assert music.asset.licence == "licence not declared"


def test_duck_depth_is_never_positive_and_zero_turns_ducking_off() -> None:
    [loud] = _run(_group(1, _music(duck_db=10.0))).music
    assert loud.duck == Duck(enabled=True, depth_db=-10.0)
    [off] = _run(_group(1, _music(duck_db=0.0))).music
    assert off.duck.enabled is False and off.duck.depth_db == 0


def test_anchor_music_keeps_its_anchor() -> None:
    anchor = Anchor(first_word="w_0002", last_word="w_0003")
    [music] = _run(_group(1, _music(placement=anchor))).music
    assert music.placement == AnchorPlacement(
        anchor=WordAnchor(first_word="w_0002", last_word="w_0003")
    )


def test_music_in_a_disabled_group_is_absent() -> None:
    timeline = _run(_group(1, _music(), enabled=False))
    assert timeline.music == []
