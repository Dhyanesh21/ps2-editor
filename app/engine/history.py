"""Operation-log history (M6). Pure: every function returns a new History.

Undo, redo and restore only switch groups on and off. A group is never deleted, so any earlier
state can be replayed again.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import ConfigDict

from app.engine.models import EditGroup, HistoryAction, Operation, Strict

ActionName = Literal["add_group", "toggle_off", "toggle_on"]


class HistoryError(Exception):
    """A history request that cannot be done. `code` is listed in the README error table."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class History(Strict):
    model_config = ConfigDict(frozen=True)

    groups: tuple[EditGroup, ...] = ()
    done: tuple[HistoryAction, ...] = ()  # undo stack, oldest first
    undone: tuple[HistoryAction, ...] = ()  # redo stack, most recently undone last


def _find(history: History, group_id: str) -> EditGroup:
    for group in history.groups:
        if group.group_id == group_id:
            return group
    raise HistoryError("UNKNOWN_GROUP")


def _with_enabled(
    groups: tuple[EditGroup, ...], group_id: str, enabled: bool
) -> tuple[EditGroup, ...]:
    return tuple(
        group.model_copy(update={"enabled": enabled}) if group.group_id == group_id else group
        for group in groups
    )


def _enabled_after(action: ActionName, forward: bool) -> bool:
    """add_group and toggle_on leave the group on, toggle_off leaves it off; undo flips that."""
    enabled = action != "toggle_off"
    return enabled if forward else not enabled


def add_group(history: History, instruction: str, ops: Sequence[Operation]) -> History:
    seq = len(history.groups) + 1
    group = EditGroup(group_id=f"g_{seq:04d}", seq=seq, instruction=instruction, ops=list(ops))
    action = HistoryAction(action="add_group", group_id=group.group_id)
    return History(groups=(*history.groups, group), done=(*history.done, action), undone=())


def _toggle(history: History, group_id: str, action: ActionName, enabled: bool) -> History:
    if _find(history, group_id).enabled == enabled:
        raise HistoryError("GROUP_STATE_UNCHANGED")
    return History(
        groups=_with_enabled(history.groups, group_id, enabled),
        done=(*history.done, HistoryAction(action=action, group_id=group_id)),
        undone=(),
    )


def toggle_off(history: History, group_id: str) -> History:
    return _toggle(history, group_id, "toggle_off", enabled=False)


def toggle_on(history: History, group_id: str) -> History:
    return _toggle(history, group_id, "toggle_on", enabled=True)


def restore(history: History, group_id: str) -> History:
    """Put removed content back by switching off the group that removed it."""
    return toggle_off(history, group_id)


def undo(history: History) -> History:
    if not history.done:
        raise HistoryError("NOTHING_TO_UNDO")
    last = history.done[-1]
    enabled = _enabled_after(last.action, forward=False)
    return History(
        groups=_with_enabled(history.groups, last.group_id, enabled),
        done=history.done[:-1],
        undone=(*history.undone, last),
    )


def redo(history: History) -> History:
    if not history.undone:
        raise HistoryError("NOTHING_TO_REDO")
    last = history.undone[-1]
    enabled = _enabled_after(last.action, forward=True)
    return History(
        groups=_with_enabled(history.groups, last.group_id, enabled),
        done=(*history.done, last),
        undone=history.undone[:-1],
    )


def enabled_groups(history: History) -> tuple[EditGroup, ...]:
    return tuple(sorted((g for g in history.groups if g.enabled), key=lambda g: g.seq))
