# External tools and images

| Tool | Role | License | Link |
|---|---|---|---|
| FastAPI 0.143.3 | HTTP API | MIT | https://github.com/fastapi/fastapi |
| Starlette 1.8.0 | ASGI toolkit under FastAPI | BSD-3-Clause | https://github.com/Kludex/starlette |
| httpx2 2.13.1 | HTTP client (Pydantic's fork of httpx), dev/tests | BSD-3-Clause | https://pydantic.dev/docs/httpx2 |
| RQ | Job queue | BSD-2-Clause | https://github.com/rq/rq |
| Redis 7.2 | Queue broker (newer versions are RSAL/SSPL/AGPL, see ADR-0001) | BSD-3-Clause | https://redis.io/legal/licenses/ |
| PostgreSQL 16 | Database | PostgreSQL License | https://www.postgresql.org/about/licence/ |
| SeaweedFS 4.48 | Local S3-compatible storage (AWS S3 on EC2) | Apache-2.0 | https://github.com/seaweedfs/seaweedfs |
| ffmpeg | Rendering, one filter graph per render | LGPL-2.1+; GPL-2+ when built with GPL components (Debian's build) | https://ffmpeg.org/legal.html |
| Python 3.12 | Runtime (`python:3.12-slim` image) | PSF License | https://docs.python.org/3/license.html |

Licenses for the Python packages were read from PyPI metadata; Redis and SeaweedFS come from ADR-0001.
