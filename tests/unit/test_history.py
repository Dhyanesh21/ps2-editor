"""Task 1.2: operation-log history. Undo, redo and restore toggle groups, never delete them."""

from collections.abc import Callable

import pytest

from app.engine.history import (
    History,
    HistoryError,
    add_group,
    enabled_groups,
    redo,
    restore,
    toggle_off,
    toggle_on,
    undo,
)
from app.engine.models import OpCut, Provenance


def _cut(start: int, end: int) -> OpCut:
    return OpCut(src_ms=(start, end), why=Provenance(instruction="cut"))


def _history(count: int) -> History:
    history = History()
    for n in range(count):
        history = add_group(history, f"instruction {n + 1}", [_cut(n * 1000, n * 1000 + 500)])
    return history


def _enabled_ids(history: History) -> list[str]:
    return [group.group_id for group in enabled_groups(history)]


def _code(error: pytest.ExceptionInfo[HistoryError]) -> str:
    return error.value.code


def test_add_group_assigns_sequential_ids_and_enables_the_group() -> None:
    history = _history(3)
    assert [(g.group_id, g.seq, g.enabled) for g in history.groups] == [
        ("g_0001", 1, True),
        ("g_0002", 2, True),
        ("g_0003", 3, True),
    ]
    assert history.groups[1].instruction == "instruction 2"


def test_undo_then_redo_round_trip() -> None:
    history = _history(2)
    undone = undo(history)
    assert _enabled_ids(undone) == ["g_0001"]
    assert _enabled_ids(redo(undone)) == ["g_0001", "g_0002"]


def test_undo_of_add_group_disables_the_group_it_does_not_delete_it() -> None:
    undone = undo(_history(2))
    assert len(undone.groups) == 2
    assert undone.groups[1].enabled is False


def test_new_group_after_undo_clears_redo() -> None:
    history = add_group(undo(_history(2)), "new", [_cut(0, 100)])
    with pytest.raises(HistoryError) as error:
        redo(history)
    assert _code(error) == "NOTHING_TO_REDO"


def test_toggle_off_g_0002_then_undo_turns_it_back_on() -> None:
    history = toggle_off(_history(3), "g_0002")
    assert _enabled_ids(history) == ["g_0001", "g_0003"]
    assert _enabled_ids(undo(history)) == ["g_0001", "g_0002", "g_0003"]


def test_undo_reverses_only_the_last_action() -> None:
    history = add_group(toggle_off(_history(3), "g_0002"), "fourth", [_cut(0, 100)])
    undone = undo(history)
    assert _enabled_ids(undone) == ["g_0001", "g_0003"]
    assert _enabled_ids(undo(undone)) == ["g_0001", "g_0002", "g_0003"]


def test_toggle_on_and_its_undo() -> None:
    off = toggle_off(_history(2), "g_0001")
    on = toggle_on(off, "g_0001")
    assert _enabled_ids(on) == ["g_0001", "g_0002"]
    assert _enabled_ids(undo(on)) == ["g_0002"]


def test_redo_re_applies_the_last_undone_action() -> None:
    history = toggle_off(_history(2), "g_0001")
    assert _enabled_ids(redo(undo(history))) == ["g_0002"]


def test_restore_switches_the_group_off_and_is_undoable() -> None:
    history = restore(_history(3), "g_0002")
    assert _enabled_ids(history) == ["g_0001", "g_0003"]
    assert [a.action for a in history.done][-1] == "toggle_off"
    assert _enabled_ids(undo(history)) == ["g_0001", "g_0002", "g_0003"]


@pytest.mark.parametrize(
    ("operation", "code"), [(undo, "NOTHING_TO_UNDO"), (redo, "NOTHING_TO_REDO")]
)
def test_undo_and_redo_on_empty_history_raise_their_codes(
    operation: Callable[[History], History], code: str
) -> None:
    with pytest.raises(HistoryError) as error:
        operation(History())
    assert _code(error) == code


def test_undo_runs_out_after_every_action_is_undone() -> None:
    history = undo(undo(_history(2)))
    with pytest.raises(HistoryError) as error:
        undo(history)
    assert _code(error) == "NOTHING_TO_UNDO"


@pytest.mark.parametrize("operation", [toggle_off, toggle_on, restore])
def test_unknown_group_raises(operation: Callable[[History, str], History]) -> None:
    with pytest.raises(HistoryError) as error:
        operation(_history(1), "g_0099")
    assert _code(error) == "UNKNOWN_GROUP"


@pytest.mark.parametrize(("operation", "group_id"), [(toggle_on, "g_0001"), (toggle_off, "g_0002")])
def test_toggle_to_the_same_state_raises(
    operation: Callable[[History, str], History], group_id: str
) -> None:
    history = toggle_off(_history(2), "g_0002")
    with pytest.raises(HistoryError) as error:
        operation(history, group_id)
    assert _code(error) == "GROUP_STATE_UNCHANGED"


def test_groups_are_never_deleted() -> None:
    history = _history(3)
    for step in (
        lambda h: toggle_off(h, "g_0001"),
        undo,
        redo,
        lambda h: restore(h, "g_0003"),
        undo,
    ):
        history = step(history)
        assert [g.group_id for g in history.groups] == ["g_0001", "g_0002", "g_0003"]


def test_enabled_groups_are_in_seq_order_after_toggling_back() -> None:
    history = toggle_on(toggle_off(toggle_off(_history(4), "g_0001"), "g_0003"), "g_0001")
    assert [g.seq for g in enabled_groups(history)] == [1, 2, 4]


def test_functions_never_change_the_history_they_are_given() -> None:
    history = toggle_off(_history(3), "g_0002")
    before = history.model_dump()
    for step in (undo, lambda h: add_group(h, "x", [_cut(0, 1)]), lambda h: toggle_on(h, "g_0002")):
        step(history)
    assert history.model_dump() == before


def test_worked_example_shape_restore_then_undo() -> None:
    history = _history(4)  # g_0002 stands for "cut the first 30 s"
    assert _enabled_ids(history) == ["g_0001", "g_0002", "g_0003", "g_0004"]
    history = restore(history, "g_0002")
    assert _enabled_ids(history) == ["g_0001", "g_0003", "g_0004"]
    history = undo(history)
    assert _enabled_ids(history) == ["g_0001", "g_0002", "g_0003", "g_0004"]
