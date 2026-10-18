# 0005. A session is its SessionState, saved as JSON

Status: accepted
Date: 2026-10-18

## Context
The API needs sessions that survive between requests and between processes (API and worker).
The engine is pure: `apply_instruction(state, instruction, deps)` returns an Answer and the next
`SessionState` (source, transcript view, history, pending question). Nothing else carries over.

## Decision
Table `sessions` (`app/db.py`) holds one row per session with the `SessionState` as JSON (JSONB on
Postgres). The timeline is never stored: it is a replay of the history on the untouched original.
An instruction locks the row (`SELECT ... FOR UPDATE`) while the engine runs. The state is
serialised in `app/jobs/sessions.py`, outside `engine/`; the engine needed no change.

## Alternatives considered
- Separate tables for groups, operations and words: more queries and a mapping layer for state
  that is always read and written whole.
- Storing the timeline too: a second copy that could disagree with the history.
- Redis only: a flush would lose the user's edit history, which the brief says must be reversible.

## Consequences
Simple, and the stored history is the audit trail. The transcript view is copied into every
session (small next to the video). The row lock queues two instructions for one session, and it
is held during an LLM call (up to the parser timeout). A change to the state's models needs a
migration of stored JSON; with `create_all` (ADR-0003) there is none yet.
