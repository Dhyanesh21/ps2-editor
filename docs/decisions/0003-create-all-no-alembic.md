# 0003. Create tables at startup; no Alembic yet

Status: accepted
Date: 2026-10-18

## Context
Task 2.4 adds the first database tables: `videos`, `transcripts` and `jobs`. Nothing is deployed,
no data needs to survive a schema change, and the brief asks for no new frameworks without an
ADR saying why.

## Decision
`app/db.py` calls `Base.metadata.create_all` when the API or the worker first asks for a
session factory. It only creates missing tables and never alters existing ones. There is no
migration tool.

## Alternatives considered
- Alembic from day one: adds a tool, a `versions/` folder and a deploy step to guard three tables
  that can still change shape freely.
- Drop and recreate on every start: loses jobs and transcripts, and costs a paid Deepgram call
  to get a transcript back.

## Consequences
During development a column change means dropping the table (`docker compose down -v` clears
local data). Add Alembic, with a baseline of the then-current tables, before the first schema
change that has to keep real data. Revisit when the first deployed environment exists.
