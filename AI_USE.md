# AI use log
Format: date | tool | what the AI did | what I decided | check

2026-10-17 | Claude (chat) | Helped research options and draft design docs, CLAUDE.md and prototypes | I chose all 37 design decisions and the problem statement | prototypes run, 22/22 timeexpr tests pass
2026-10-17 | Claude (chat) | Drafted Claude Code permissions and 3 project skills | I chose what's allowed (commit/push stay manual) | checked in /permissions
2026-10-17 | Claude Code | Wrote tests first, then app/engine/models.py (Intent, Operation, Timeline) and hashing.py, in 4 reviewed steps | I approved the plan, kept the prototype's original example strings, chose known-first-party over fmt:off, and had exclude_none=False spelled out | 71 unit tests pass, ruff + mypy --strict clean, Timeline dumps validate against the JSON schema
2026-10-17 | Claude Code | Wrote tests first, then app/engine/history.py (undo, redo, restore as pure functions) and a minimal README.md error table, in reviewed steps | I approved the plan, chose "undo of add_group disables the group" and a minimal README now, and approved the 3 extra error codes | 92 unit tests pass, ruff + mypy --strict clean
