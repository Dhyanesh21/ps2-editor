# Problems we hit

Format: symptom, cause, fix, lesson. Only problems we have evidence for are listed.

## 1. MinIO: an old cached copy was used
- Symptom: the MinIO container ran an older version than expected.
- Cause: Docker reuses an image it already downloaded instead of fetching a new one.
- Fix: we dropped MinIO (AGPL-3.0, archived) for SeaweedFS 4.48. See ADR-0001.
- Lesson: pin exact image versions and run `docker compose pull` when in doubt.

## 2. Redis 7.4 to 7.2 downgrade
- Symptom: Redis would not start after the image went from 7.4 to 7.2.
- Cause: the saved data file (RDB) from 7.4 has a newer format than 7.2 can read.
- Fix: remove the `redisdata` volume and start fresh. Safe, because it only held a dev queue.
- Lesson: a downgrade needs a fresh volume. Redis 7.2 is pinned for its BSD-3-Clause licence (ADR-0001).

## 3. httpx2 for the test client
- Symptom: a warning/failure from `TestClient` in `tests/test_health.py`.
- Cause: the pinned Starlette uses `httpx2` (Pydantic's fork of httpx) for `TestClient`.
- Fix: pin `httpx2==2.13.1` in the `dev` extra of `pyproject.toml`. Licence recorded in `SOURCES.md`.
- Lesson: when a library swaps a dependency, pin the new one and record its licence.

## 4. Windows line endings in .gitignore
- Symptom: ignore patterns could silently fail to match.
- Cause: Windows ends lines with `\r\n`. The stray `\r` becomes part of the pattern, so `.env` would not match the file `.env`.
- Fix: the file now uses `\n` endings (checked with `cat -A .gitignore`, no `^M`).
- Check: `git check-ignore -v .env` must print the rule that ignores it.
- Lesson: `.env` is also on the Claude Code deny list, so two layers protect the secrets.

## 5. `.venv/bin/pip: No such file or directory`
- Symptom: the command failed with a missing-file error. It was not a permissions problem.
- Cause: the venv was made by `uv`, which does not install `pip`.
- Fix: use `uv pip install ...` (or `python -m ensurepip`).
- Lesson: read the error text. "No such file" means missing, "Permission denied" means not allowed.
