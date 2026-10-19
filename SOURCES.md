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
| fonts-dejavu-core (DejaVu Sans) | The font burned-in captions are drawn with (`app/media/captions.py`); the slim image has no fonts, so without it libass shows nothing | Bitstream Vera licence for the glyphs, DejaVu's own changes public domain: free to use, embed and redistribute with the notice kept (`/usr/share/doc/fonts-dejavu-core/copyright`, read on the dev host, package 2.37-8) | https://dejavu-fonts.github.io/ |
| Python 3.12 | Runtime (`python:3.12-slim` image) | PSF License | https://docs.python.org/3/license.html |
| gpt-oss-120b via Groq API | LLM intent parser | Model: Apache-2.0. API: Groq Services Agreement §3.1 allows app integration; outputs owned by us (§8.1); no free-tier commercial restriction | https://console.groq.com/docs/legal/services-agreement |
| gpt-oss-120b and gpt-oss-20b prices (render manifest cost estimate) | `LlmSettings.llm_usd_per_mtok` (`LLM_USD_PER_MTOK`): 0.15 / 0.60 USD per million input / output tokens for `openai/gpt-oss-120b`, 0.075 / 0.30 for `openai/gpt-oss-20b`, used only for the `cost_estimate` in `manifest.json` | Not a licence. Read from Groq's own model pages on 2026-10-19 (cached input, 0.075 and 0.037, is not used: we count all prompt tokens at the full rate, so the estimate errs high) | https://console.groq.com/docs/model/openai/gpt-oss-120b, https://console.groq.com/docs/model/openai/gpt-oss-20b |
| Groq client | none: `app/parser/llm.py` calls the Groq API with stdlib `urllib` (same pattern as `app/media/stt.py`), so no client library or extra licence is added. Structured-output rules read from the Groq docs on 2026-10-18 | n/a | https://console.groq.com/docs/structured-outputs |
| Deepgram API (nova-2; nova-3 selectable) | Speech to text, behind the adapter in `app/media/stt.py` (`STT_PROVIDER=mock` by default without a key) | Commercial service, not open source. Terms (https://deepgram.com/terms): section 3.4 we keep ownership of our content and its output; section 3.2 Deepgram may use submitted content to train and test its models; section 3.3 a per-request opt-out exists (sent by default since Task 2.4, `DEEPGRAM_MIP_OPT_OUT`, see the note below). Read through a page summary on 2026-10-18: confirm the wording on the live page before relying on it | https://deepgram.com/terms |
| Deepgram nova-2 price (render manifest cost estimate) | `MediaSettings.stt_usd_per_minute`, default 0.0043 USD per audio minute, used only for the `cost_estimate` in `manifest.json` | Not a licence. Two sources agree on 0.0043: our own nova-2 request (Console, 2026-10-18: $0.08951 for 1248 s) and the official page, which lists pre-recorded Nova-3 monolingual pay-as-you-go at $0.0043/min (read 2026-10-18). The official page no longer lists a nova-2 pre-recorded rate (only streaming, $0.35/hour), so the nova-2 batch rate is confirmed by the invoice figure, not by a published price. The earlier default 0.0058 came from third-party summaries and is dropped | https://deepgram.com/pricing |
| jsonschema 4.26 | Dev only: checks timelines against `schemas/timeline.schema.json` | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications 2025.9.1, referencing 0.37, rpds-py 2026.9.1, attrs 26.1 | Dev only: dependencies of jsonschema | MIT (COPYING / LICENSE file in each installed distribution) | https://github.com/python-jsonschema/jsonschema-specifications |
| typing-extensions 4.16 | Dev only: dependency of referencing | PSF-2.0 (LICENSE file in the installed distribution) | https://github.com/python/typing_extensions |
| hypothesis 6.170.1 | Dev only: property-based tests of replay (`tests/unit/test_replay_properties.py`) | MPL-2.0 (file-level copyleft; used as a test tool, not shipped or modified; `licenses/LICENSE.txt` in the installed distribution) | https://github.com/HypothesisWorks/hypothesis |
| sortedcontainers 2.4.0 | Dev only: dependency of hypothesis | Apache-2.0 (LICENSE file in the installed distribution) | https://github.com/grantjenks/python-sortedcontainers |

Deepgram note: audio sent to the API may be used by Deepgram for model training unless the request opts out (terms section 3.2). Deepgram's own page (https://developers.deepgram.com/docs/the-deepgram-model-improvement-partnership-program, read 2026-10-18) confirms the opt-out: `mip_opt_out=true` on each request excludes it from the Model Improvement Program, including pre-recorded requests, and opted-out data is kept only while the request is processed. That page says nothing about price or about whether a trial account is in the program by default; a community answer claims opting out costs more, which is unconfirmed. The request sends it by default (`DEEPGRAM_MIP_OPT_OUT=true`, Task 2.4). First live request (2026-10-18, nova-2, `mip_opt_out=true`, 1248 s of audio, `deepgram_ami_es2002a.json`): the Console showed $0.08951, about $0.0043 per audio minute. We have no request without the opt-out to compare against, so whether it changed the price is still unknown; the figure only bounds the cost of opting out at this rate.

Licenses for the Python packages were read from PyPI metadata; the boto3 family, urllib3 and pydantic-settings were read from the installed distributions inside the API container (metadata and LICENSE files); Redis and SeaweedFS come from ADR-0001.

## Test media (files not in git; kept in samples/)
| file | source | licence | consent | sha256 |
|---|---|---|---|---|
| me_1speaker.mp4 | recorded by me, 2026-10-18 | my own | n/a (me) | 9d14d4a045afe32b5036ae24ea3656f94001431da37e597aca6bce2adfe492cd |
| me_short.mp4 | recorded by me, 2026-10-18 | my own | n/a (me) | dfbb78f90e5e1b36fa55dedc41159306284ed7655e90a41dadcb799682822489 |
| 20261018_132651.mp4 | recorded by me, 2026-10-18 | my own | n/a (me) | 018179bbb94f5f3b8615d2de02c0ea90fd08e4b5c110b953b916dd658a68b4d7 |
| ami_ES2002a.mp4 | AMI Meeting Corpus, meeting ES2002a, 4 speakers, 1248 s (https://groups.inf.ed.ac.uk/ami/corpus/) | CC BY 4.0 (text in `samples/ami/CCBY4.0.txt`); attribution to the AMI corpus is required | none collected by us; a public research corpus released under that licence | 7af889f74bf8084c16a6867ba5c04ac7b83e022cec8334e94f5da5b7eb195e19 |

## Test transcripts (in git; `tests/fixtures/`)
Raw Deepgram pre-recorded responses for the clips above (16 kHz mono WAV made by `app/media/normalise.py`), captured 2026-10-18 with `filler_words=true`, `diarize=true`, `smart_format=false`, `punctuate=true`. The first six contain only my own words; `deepgram_ami_es2002a.json` contains the words of four AMI participants, kept under the corpus's CC BY 4.0 licence. None contain an API key. The model choice is in ADR-0002.

| file | clip | model |
|---|---|---|
| deepgram_sample.json | me_short.mp4 | nova-2 |
| deepgram_long.json | me_1speaker.mp4 | nova-2 |
| deepgram_third.json | 20261018_132651.mp4 | nova-2 |
| deepgram_nova3_sample.json | me_short.mp4 | nova-3 |
| deepgram_nova3_long.json | me_1speaker.mp4 | nova-3 |
| deepgram_nova3_third.json | 20261018_132651.mp4 | nova-3 |
| deepgram_ami_es2002a.json | ami_ES2002a.mp4 (captured with `prototypes/capture_deepgram.py`, `mip_opt_out=true`) | nova-2 |
