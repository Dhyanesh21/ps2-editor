# IncuBrix PS2: prompt-based video editing engine

Turns typed instructions into exact, reversible edits on a talking-head video. This README is a
stub: setup steps and the architecture diagram come in Phase 9. See `CLAUDE.md` for the rules.

## Error codes

Codes are UPPER_SNAKE_CASE. Add every new code to this table.

| Code | Raised by | Meaning |
|---|---|---|
| `NOTHING_TO_UNDO` | `history.undo` | There is no recorded action left to undo: nothing was done yet, or every action is already undone. |
| `NOTHING_TO_REDO` | `history.redo` | There is no undone action to re-apply: nothing was undone yet, or a new edit or toggle cleared the redo stack. |
| `UNKNOWN_GROUP` | `history.toggle_off`, `toggle_on`, `restore` | The given `group_id` is not in the history. |
| `GROUP_STATE_UNCHANGED` | `history.toggle_off`, `toggle_on`, `restore` | The group is already in the requested state (already off, or already on), so nothing would change and no undo step is recorded. |

The history functions raise these as `HistoryError`, which carries the code in `.code`.
