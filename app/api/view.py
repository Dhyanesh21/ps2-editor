"""A job as the caller sees it: the answer to GET /jobs/{id} and the body of a callback."""

from app.api.errors import error_body
from app.api.schemas import PUBLIC_STATUS, JobView
from app.db import Job
from app.jobs.status import render_links
from app.storage.base import ObjectStore


def job_view(job: Job, store: ObjectStore, link_expires_s: int) -> JobView:
    succeeded = job.status == "done"
    links = (
        render_links(store, job.id, link_expires_s) if succeeded and job.kind == "render" else {}
    )
    error = None
    if job.status == "failed":
        _, error = error_body(job.error_code or "INTERNAL_ERROR", retryable=job.retryable)
    return JobView(
        job_id=job.id,
        kind=job.kind,
        status=PUBLIC_STATUS[job.status],
        progress=job.progress,
        video_id=job.video_id,
        links=links,
        error=error,
    )
