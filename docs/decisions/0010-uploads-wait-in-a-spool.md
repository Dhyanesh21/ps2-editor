# 0010. An upload waits in a shared spool; the intake job stores it

Status: accepted
Date: 2026-10-19

## Context
The form's I3 says anything slower than two seconds runs as a job. `POST /api/v1/videos` stored
the original in S3 before answering, and that write is the slow part: 2.37 s at 50 MiB and 3.68 s
at 250 MiB against SeaweedFS (the limit is 512 MiB). The request also wrote the body to disk twice
before that: Starlette's form parser spools the file to a temporary file of its own.

## Decision
The route reads the multipart body in one pass (`app/api/upload_stream.py`): the file part goes
straight into `UPLOAD_SPOOL_DIR` under a name of its own while it is hashed, and the route answers
202 with the video id. `submit_upload` hands the file to a job by renaming it to its sha256; the
intake job stores it with `put_source` (write-once, keyed by the hash of the bytes, checked before
anything is stored) as its first stage, then deletes it. Compose mounts one volume, `uploads`, at
`/uploads` in the api and the worker. A refused, replayed or already-ready upload removes only its
own copy; only a job removes a sha256 file, and a job whose file is gone reads the original from
storage. The idempotency layer and the route share the one read (`upload_of`).

Measured 2026-10-19 inside the api container (AMD Ryzen 7 7735HS, Docker on WSL2, SeaweedFS), POST
until the 202, 3 runs each: 50 MiB 0.31-0.42 s, 100 MiB 0.61-0.88 s, 250 MiB 1.30-1.75 s,
500 MiB 2.84-2.97 s (one outlier at 9.94 s while the worker was storing an earlier upload).

## Alternatives considered
- A temporary S3 object instead of a local spool: the same slow S3 write, still inline.
- A background thread in the API process for the S3 write: a restart mid-write loses the upload,
  and it is not a job.
- A raw-body upload (`Content-Type: video/*`, no multipart parsing): faster still, but a second
  way in for every client, the runner and the contract; kept for later if 500 MiB uploads matter.
- Lowering the 512 MiB limit: our own 3.7-minute phone clip is 410 MB.

## Consequences
- Uploads up to about 300 MiB answer within two seconds; the largest ones (about 500 MiB) still
  take about 3 s, so I3 stays Partial for those.
- The api and the worker must share a disk: true for compose and for the single EC2 host. Several
  hosts would need a shared filesystem or the raw-body route plus an S3 multipart upload.
- An upload whose job never runs (the queue lost it) leaves a file in the spool; nothing cleans the
  spool yet.
- M1 still holds: the original is written once, under the hash of its own bytes, by the job.
