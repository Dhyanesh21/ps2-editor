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
| `UNKNOWN_WORD` | `replay.replay` | A reorder or caption operation names a word id that is not in the transcript. |
| `REORDER_INTO_SELF` | `replay.replay` | A reorder asks to place a block after a word that lies inside that same block. |
| `UNRESOLVED_RELATIVE_SIZE` | `replay.replay` | A caption or style op still has a relative size (`bigger`/`smaller`). The resolver must turn it into `s`, `m`, `l` or `xl` first. |
| `STYLE_TARGET_MISSING` | `replay.replay` (a timeline warning, not an exception) | A style op names a caption that is not in this timeline, usually because its caption's group is switched off. The style is skipped. |
| `OUT_OF_RANGE` | `timemap.output_to_source` | The output time is negative or at/after the end of the edited video, so no original moment plays there. |
| `SUB_FRAME_SEGMENT_DROPPED` | `replay.replay` (a timeline warning, not an exception) | A piece of the original is shorter than one frame (on the source, or after speed on the output), so it was left out of the timeline and the words in it count as cut. The resolver should snap cut edges to frames so this is rare (Task 3.3). |
| `STORAGE_NOT_FOUND` | `ObjectStore.get_bytes`, `ensure_bucket` | The object (or bucket) does not exist. `exists` turns this into `False` instead of raising. |
| `STORAGE_UNAVAILABLE` | `ObjectStore` methods | The store could not be reached (connection refused, timeout, DNS) or failed in some other unexpected way. Storage-dependent API routes answer 503 with this code. |
| `STORAGE_ACCESS_DENIED` | `ObjectStore` methods, `ensure_bucket` | The store refused our credentials or permissions (401/403). A missing bucket is only created on a real 404, never on this. |

The history functions raise these as `HistoryError`, replay raises `ReplayError`, timemap raises `TimeMapError` and the object store raises `StorageError`; all carry the code in `.code`.
