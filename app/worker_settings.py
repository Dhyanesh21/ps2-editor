"""Loaded by `rq worker -c app.worker_settings`, before the worker takes its first job.

RQ forks a fresh work-horse process for every job, so whatever the child imports is thrown away
with it. Importing the job modules here, in the parent, means every child already has them: measured
on the dev stack, `import app.jobs.instructions` alone cost 0.68 s per job.

The trade is process isolation. These modules are now shared by every job for as long as the worker
lives, instead of being loaded fresh for each. That is fine only while nothing process-wide is built
at import time: no database engine and no Redis connection, since one opened here would be shared by
every child after the fork. The factories are lazy and cached on first use (`get_session_factory`,
`get_store`), and `tests/unit/test_worker_preload.py` fails if importing this module builds any.
"""

from app.jobs import callbacks, fetch, instructions, intake, render

__all__ = ["callbacks", "fetch", "instructions", "intake", "render"]
