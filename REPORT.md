# Report

*Stub. The full report (2 to 4 pages) is written in Phase 9.2; this file only holds what must not be lost until then.*

## What does not work

- Two instructions sent to one session in quick succession are applied under the session's row lock but not necessarily in the order sent if more than one RQ worker runs; not live today, because Compose runs one worker (ADR-0008).
