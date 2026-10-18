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
| boto3 1.43.114 | S3 client for the object store adapter (`app/storage/s3.py`) | Apache-2.0 (LICENSE and NOTICE in the installed distribution) | https://github.com/boto/boto3 |
| botocore 1.43.114, s3transfer 0.19.2 | Dependencies of boto3 | Apache-2.0 (LICENSE.txt and NOTICE in each installed distribution) | https://github.com/boto/botocore |
| jmespath 1.1.0 | Dependency of botocore | MIT (LICENSE in the installed distribution) | https://github.com/jmespath/jmespath.py |
| python-dateutil 2.9.0.post0 | Dependency of botocore | Dual: Apache-2.0 or BSD (LICENSE and the trove classifiers in the installed distribution) | https://github.com/dateutil/dateutil |
| six 1.17.0 | Dependency of python-dateutil | MIT (LICENSE in the installed distribution) | https://github.com/benjaminp/six |
| urllib3 2.8.0 | HTTP client under botocore | MIT (LICENSE.txt in the installed distribution) | https://github.com/urllib3/urllib3 |
| pydantic-settings 2.16.0 | Reads the `S3_*` environment variables (`app/storage/config.py`) | MIT (LICENSE in the installed distribution) | https://github.com/pydantic/pydantic-settings |
| ffmpeg | Rendering, one filter graph per render | LGPL-2.1+; GPL-2+ when built with GPL components (Debian's build) | https://ffmpeg.org/legal.html |
| Python 3.12 | Runtime (`python:3.12-slim` image) | PSF License | https://docs.python.org/3/license.html |
| gpt-oss-120b via Groq API | LLM intent parser | Model: Apache-2.0. API: Groq Services Agreement §3.1 allows app integration; outputs owned by us (§8.1); no free-tier commercial restriction | https://console.groq.com/docs/legal/services-agreement |
| jsonschema 4.26 | Dev only: checks timelines against `schemas/timeline.schema.json` | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications 2025.9.1, referencing 0.37, rpds-py 2026.9.1, attrs 26.1 | Dev only: dependencies of jsonschema | MIT (COPYING / LICENSE file in each installed distribution) | https://github.com/python-jsonschema/jsonschema-specifications |
| typing-extensions 4.16 | Dev only: dependency of referencing | PSF-2.0 (LICENSE file in the installed distribution) | https://github.com/python/typing_extensions |
| hypothesis 6.170.1 | Dev only: property-based tests of replay (`tests/unit/test_replay_properties.py`) | MPL-2.0 (file-level copyleft; used as a test tool, not shipped or modified; `licenses/LICENSE.txt` in the installed distribution) | https://github.com/HypothesisWorks/hypothesis |
| sortedcontainers 2.4.0 | Dev only: dependency of hypothesis | Apache-2.0 (LICENSE file in the installed distribution) | https://github.com/grantjenks/python-sortedcontainers |

Licenses for the Python packages were read from PyPI metadata; the boto3 family, urllib3 and pydantic-settings were read from the installed distributions inside the API container (metadata and LICENSE files); Redis and SeaweedFS come from ADR-0001.

## Test media (files not in git; kept in samples/)
| file | source | licence | consent | sha256 |
|---|---|---|---|---|
| me_1speaker.mp4 | recorded by me, 2026-10-18 | my own | n/a (me) | 9d14d4a045afe32b5036ae24ea3656f94001431da37e597aca6bce2adfe492cd |
| me_short.mp4 | recorded by me, 2026-10-18 | my own | n/a (me) | dfbb78f90e5e1b36fa55dedc41159306284ed7655e90a41dadcb799682822489 |
