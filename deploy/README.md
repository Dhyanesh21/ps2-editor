# Deploy: one EC2 host in ap-southeast-2 [I1]

Runs the whole compose stack on one Ubuntu 24.04 `m7i-flex.large` (2 vCPU, 8 GiB) in Sydney, with real S3 instead
of SeaweedFS and HTTPS from Caddy on `<eip>.sslip.io`. Every command is meant to be copied as is, once
the placeholders below are replaced.

**Why Sydney, not Mumbai.** The account sits in an AWS Organization whose root carries an AWS-created SCP,
`AdvancedModeRegionRestrictionSecurityControlPolicy`. It denies every action outside `ap-southeast-2`, `us-east-1` and
`us-west-2`, and in the last two allows only global services (IAM, billing, Route 53), so no EC2. Only
`ap-southeast-2` allows everything. The delegated admin account cannot edit the policy, and it is 11 characters
short of the 5,120-character SCP limit, so even adding one region means removing an entry. Expect about
130-150 ms per request from India.

| Placeholder | Meaning | Example |
|---|---|---|
| `<eip>` | the Elastic IP | `3.105.10.20` |
| `<bucket>` | the S3 bucket, globally unique, no dots | `incubrix-ps2-dhyanesh` |
| `<key.pem>` | the EC2 key pair file on the laptop | `~/.ssh/incubrix-ec2.pem` |

Shorthand used on the server from step 2 on (put it in `~/.bashrc`):

```bash
echo "alias dc='docker compose -f docker-compose.yml -f docker-compose.prod.yml'" >> ~/.bashrc && source ~/.bashrc
```

**Never print a secret.** Nothing below runs `cat .env`, `echo $API_TOKEN` or `docker compose config` on the
server. Check that a variable is set with the `awk` line in step 2.4, which prints names only.

---

## 1. AWS console (region: Asia Pacific (Sydney) ap-southeast-2)

Do these in this order. The role must exist before the instance launches.

### 1.1 S3 bucket
S3 -> Create bucket:
- Name `<bucket>`, region **ap-southeast-2**. Do not use dots in the name, because download links are `https://<bucket>.s3.ap-southeast-2.amazonaws.com/...`
  and dots break their TLS certificate.
- Object Ownership: ACLs disabled. **Block all public access: ON** (all four boxes).
- Versioning off. Default encryption SSE-S3.

Download links still work while the bucket is private. They are presigned, so each one carries its own short-lived signature.

### 1.2 IAM role for the instance (this bucket only)
IAM -> Roles -> Create role -> Trusted entity "AWS service", use case **EC2** -> skip the managed policies ->
name `incubrix-ec2`. Then open the role -> Add permissions -> Create inline policy -> JSON:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "BucketCheck",
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::<bucket>"
    },
    {
      "Sid": "Objects",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": "arn:aws:s3:::<bucket>/*"
    }
  ]
}
```

Name it `incubrix-bucket-only`. `s3:ListBucket` is required. The app calls HeadBucket at startup and on every
`GET /ready` (`app/storage/s3.py: ensure_bucket`), and without that permission AWS answers 403, which becomes
`STORAGE_ACCESS_DENIED`. The app never deletes or creates buckets, so those actions are left out.

### 1.3 Security group
EC2 -> Security Groups -> Create, name `incubrix-sg`, inbound rules:

| Type | Port | Source |
|---|---|---|
| SSH | 22 | **My IP** |
| HTTP | 80 | 0.0.0.0/0 (Let's Encrypt challenge and redirect to HTTPS) |
| HTTPS | 443 | 0.0.0.0/0 |
| Custom UDP | 443 | 0.0.0.0/0 (HTTP/3, optional) |

If your home IP changes, SSH stops answering. Edit the SSH rule and pick "My IP" again. Or connect from the console with
**EC2 Instance Connect**, which needs one more SSH rule whose source is the prefix list `com.amazonaws.ap-southeast-2.ec2-instance-connect`.

### 1.4 Instance
EC2 -> Launch instance:
- Name `incubrix-ps2`. AMI **Ubuntu Server 24.04 LTS (x86_64)**. Type **m7i-flex.large**.
- Key pair: create or choose one and keep `<key.pem>` on the laptop (`chmod 400 <key.pem>`).
- Network: default VPC, auto-assign public IP on, security group `incubrix-sg`.
- Storage: **30 GiB gp3** (3000 IOPS / 125 MB/s are the free baseline).
- Advanced details:
  - IAM instance profile: **incubrix-ec2**
  - Metadata version: **V2 only (token required)**
  - **Metadata response hop limit: 2**

The hop limit matters. Containers on Docker's bridge network are one network hop further from the metadata service than
the host. With the default of 1 they get no role credentials, and every storage call fails with
`STORAGE_UNAVAILABLE`. If the instance already exists:
`aws ec2 modify-instance-metadata-options --instance-id <id> --http-tokens required --http-put-response-hop-limit 2`
(run from a machine with AWS CLI access, or change it in the console: Actions -> Instance settings -> Modify instance metadata options).

### 1.5 Elastic IP
EC2 -> Elastic IPs -> Allocate -> Associate with `incubrix-ps2`. This address is `<eip>`, and the site is
`https://<eip>.sslip.io`. sslip.io resolves `1.2.3.4.sslip.io` to `1.2.3.4`, so no DNS setup is needed.

### 1.6 Billing alerts
Billing and Cost Management -> Budgets -> Create budget -> Cost budget, monthly:
- Budget `incubrix-60`: amount **$60**, alert at 100 % of actual cost, email to you.
- Budget `incubrix-85`: amount **$85**, alert at 100 % of actual cost, email to you.

Also add a forecasted-cost alert at 100 % on the $85 budget. That way you hear about it before the money is spent.

---

## 2. Server setup

From the laptop:

```bash
ssh -i <key.pem> ubuntu@<eip>
```

### 2.1 Docker Engine and the compose plugin (Docker's own apt repository)

```bash
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker containerd
sudo usermod -aG docker ubuntu
exit   # log out and back in so the docker group applies
```

```bash
ssh -i <key.pem> ubuntu@<eip>
docker compose version   # must be 2.24.4 or newer (the override uses !reset and !override)
```

### 2.2 Swap (insurance only)

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
free -h
```

The memory budget does not count on swap. It is there so a peak during a large intake slows down instead of
being killed for running out of memory (see "Known limits").

### 2.3 Read-only deploy key and clone

```bash
ssh-keygen -t ed25519 -C "incubrix-ec2-deploy" -f ~/.ssh/github_deploy -N ""
cat >> ~/.ssh/config <<'EOF'
Host github.com
  IdentityFile ~/.ssh/github_deploy
  IdentitiesOnly yes
EOF
chmod 600 ~/.ssh/config
cat ~/.ssh/github_deploy.pub   # the PUBLIC key: safe to print
```

On GitHub go to the repo, then **Settings -> Deploy keys -> Add deploy key**. Title `incubrix-ec2`. Paste the public key and leave
**"Allow write access" unchecked**.

```bash
ssh -T git@github.com
# First time: check that the fingerprint is SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU (GitHub's ed25519 key),
# then type yes. Expected: "Hi Dhyanesh21/incubrix-ps2-editor! You've successfully authenticated..."
git clone git@github.com:Dhyanesh21/incubrix-ps2-editor.git ~/incubrix-ps2-editor
cd ~/incubrix-ps2-editor
```

### 2.4 `.env` (chmod 600, secrets never printed)

The prod override loads **only** `.env`. The dev placeholders in `.env.example` are not read on this server. A
variable missing here falls back to the code's own default, not to a dev value. That is why every variable from
`.env.example` is listed, with two more that prod needs: `AWS_DEFAULT_REGION` and `SITE_ADDRESS`.

Fill in the two placeholders first. These are not secrets:

```bash
cd ~/incubrix-ps2-editor
EIP=<eip>
BUCKET=<bucket>
```

Then write the file. The quoted `'EOF'` keeps `$` literal, and the `__X__` markers are filled in afterwards:

```bash
umask 077
cat > .env <<'EOF'
# Production .env for the EC2 host (deploy/README.md). chmod 600, never committed.

# Postgres
POSTGRES_USER=incubrix
POSTGRES_PASSWORD=__PG_PASSWORD__
POSTGRES_DB=incubrix
DATABASE_URL=postgresql://incubrix:__PG_PASSWORD__@postgres:5432/incubrix

# Redis (RQ queue)
REDIS_URL=redis://redis:6379/0

# Storage: AWS S3 through the instance role. Empty endpoint = real S3; no keys = boto3 uses the role.
S3_ENDPOINT_URL=
S3_ACCESS_KEY=
S3_SECRET_KEY=
S3_BUCKET=__BUCKET__
S3_PUBLIC_ENDPOINT_URL=
# Not in .env.example: without it boto3 signs for us-east-1 and download links to a Sydney bucket fail.
AWS_DEFAULT_REGION=ap-southeast-2

# HTTPS (not in .env.example): Caddy's site address, read by docker-compose.prod.yml
SITE_ADDRESS=__EIP__.sslip.io

# API
API_PORT=8000
# 1 GiB. The worker holds the whole file in memory until ObjectStore streams (see Known limits).
MAX_UPLOAD_BYTES=1073741824
MAX_INSTRUCTION_CHARS=2000
RESULT_LINK_EXPIRES_S=3600
API_TOKEN=__API_TOKEN__
RATE_LIMIT_REQUESTS=120
RATE_LIMIT_WINDOW_S=60
READY_TIMEOUT_S=3.0
CALLBACK_HMAC_KEY=__CALLBACK_HMAC_KEY__
CALLBACK_MAX_ATTEMPTS=4
CALLBACK_BACKOFF_S=2.0
CALLBACK_TIMEOUT_S=10
INSTRUCTION_WAIT_S=1.8
INSTRUCTION_JOB_TIMEOUT_S=300
MAX_JSON_BYTES=1048576
IDEMPOTENCY_TTL_S=86400
IDEMPOTENCY_LOCK_S=300

# Logs
LOG_LEVEL=INFO

# Files in by URL
URL_MAX_BYTES=1073741824
URL_TIMEOUT_S=60
URL_MAX_REDIRECTS=3

# AI. Provider named explicitly: a missing key must fail loudly, not fall back to the mock.
LLM_PROVIDER=groq
LLM_BASE_URL=
LLM_API_KEY=
LLM_LICENCE=
# 120b, with 20b as the fallback for bad output. There is no fallback on a daily-limit 429 (see the note below).
LLM_MODEL=openai/gpt-oss-120b
LLM_FALLBACK_MODEL=openai/gpt-oss-20b
LLM_USD_PER_MTOK=openai/gpt-oss-120b=0.15/0.60,openai/gpt-oss-20b=0.075/0.30
GROQ_API_KEY=__GROQ_API_KEY__
LLM_TIMEOUT_S=30
LLM_BACKOFF_S=1.0
LLM_MOCK_DIR=tests/fixtures/parses

# Media intake
SILENCE_NOISE_DB=-30
SILENCE_MIN_MS=300
MEDIA_TOOL_TIMEOUT_S=600

# Speech to text. Provider named explicitly, as for the LLM. Empty STT_BASE_URL = Deepgram's own address.
STT_PROVIDER=deepgram
STT_MODEL=nova-2
STT_BASE_URL=
DEEPGRAM_API_KEY=__DEEPGRAM_API_KEY__
DEEPGRAM_MIP_OPT_OUT=true
STT_MOCK_FIXTURE=tests/fixtures/deepgram_sample.json
STT_TIMEOUT_S=600
INTAKE_JOB_TIMEOUT_S=3600
RENDER_JOB_TIMEOUT_S=3600
UPLOAD_SPOOL_DIR=/uploads
STT_USD_PER_MINUTE=0.0043

# Topic search embeddings: the image bakes the model in
EMBEDDER=onnx
EMBED_MODEL_DIR=/models/all-MiniLM-L6-v2

# Sentence segmentation
SENTENCE_MAX_WORDS=40
SENTENCE_MAX_MS=15000
SENTENCE_MIN_WORDS=3

# Transcript data warnings
LOW_CONFIDENCE_THRESHOLD=0.5
LABEL_SWAP_MAX_WORDS=2
LABEL_SWAP_MAX_GAP_MS=250
EOF
chmod 600 .env
```

Generate the three random values straight into the file. They are never shown. Hex is safe inside `DATABASE_URL`:

```bash
sed -i "s|__PG_PASSWORD__|$(openssl rand -hex 24)|; s|__API_TOKEN__|$(openssl rand -hex 32)|; s|__CALLBACK_HMAC_KEY__|$(openssl rand -hex 32)|; s|__BUCKET__|$BUCKET|; s|__EIP__|$EIP|" .env
```

(The shell expands each `$(openssl ...)` once, so both `__PG_PASSWORD__` lines get the same password.)

Paste the two provider keys without echoing them or saving them in shell history:

```bash
read -rsp 'Deepgram API key: ' K; echo; sed -i "s|__DEEPGRAM_API_KEY__|$K|" .env; unset K
read -rsp 'Groq API key: ' K; echo; sed -i "s|__GROQ_API_KEY__|$K|" .env; unset K
```

Check it **without printing values**:

```bash
ls -l .env                                  # -rw------- ubuntu ubuntu
grep -c '__' .env                           # 0: no marker left unfilled
awk -F= '/^[A-Z]/{print $1, (length($2) ? "set" : "EMPTY")}' .env | column -t
```

`EMPTY` is correct for: `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_PUBLIC_ENDPOINT_URL`, `LLM_BASE_URL`,
`LLM_API_KEY`, `LLM_LICENCE`, `STT_BASE_URL`. Every other variable must say `set`.

**LLM models.** Prod runs `LLM_MODEL=openai/gpt-oss-120b` with `LLM_FALLBACK_MODEL=openai/gpt-oss-20b` (since
2026-10-20; it ran 20b for both earlier that day while the 120b daily quota was used up). The fallback model covers
**bad output only**. On an HTTP 429 the client waits `LLM_BACKOFF_S` once, retries the **same** model, and then
answers `PROVIDER_UNAVAILABLE` (`app/parser/llm.py`, `chat_json`). The test that pins this is
`tests/unit/test_parser_llm.py::test_429_twice_is_provider_unavailable_after_one_backoff`. **No fallback on a
daily-limit 429 is implemented**, so when 120b's daily quota is spent, every instruction that is not in the parse
cache is rejected with `PROVIDER_UNAVAILABLE` until Groq's daily reset. This was a deliberate choice: 120b reads the
hard cases better (4.6), and the risk is accepted. To move to 20b for the rest of the day (each model has its own
daily bucket):

```bash
sed -i 's|^LLM_MODEL=.*|LLM_MODEL=openai/gpt-oss-20b|' .env && dc up -d api worker
```

The parse cache does not know which model wrote a row (key = instruction + context), so a parse one model got wrong
keeps replaying after a switch. To make every instruction parse again on the new model, empty the cache, then restore
the laptop's rows (4.3) if they were made on that model:

```bash
dc exec -T postgres psql -U incubrix -d incubrix -c 'TRUNCATE llm_parse_cache'
```

---

## 3. `docker-compose.prod.yml`: what it changes

| Choice | Why |
|---|---|
| `seaweedfs` gets `profiles: [dev-storage]`, and `depends_on: !override` on api and worker drops it | storage is S3 through the IAM role, and nothing waits for a service that never starts |
| `env_file: !override` is `.env` only, `required: true` | the dev placeholders (`API_TOKEN=dev-token-change-me`, the SeaweedFS endpoint) cannot leak in, and a missing `.env` stops the start |
| `api` has `ports: !reset []`, and only `caddy` publishes 80 and 443 | the API, Postgres and Redis can only be reached inside the compose network |
| Caddy on `${SITE_ADDRESS}`, certificate kept in the `caddy_data` volume | automatic HTTPS (Let's Encrypt, with ZeroSSL as Caddy's fallback). Keeping the volume means a restart does not ask for a new certificate and hit rate limits |
| `request_body max_size 1100MB` | just above `MAX_UPLOAD_BYTES` (1 GiB), so an upload that is too big reaches the API and gets our JSON error envelope, not a bare proxy 413 |
| `restart: unless-stopped` on every service | comes back after a crash and after a reboot (Docker is enabled at boot) |
| `json-file` logs, `max-size: 10m`, `max-file: "5"` | at most 50 MB of logs per container, so a review that lasts several weeks cannot fill the disk |

Validate the merge without starting anything. The output contains secrets, so print only the service names:

```bash
dc config --services        # api worker postgres redis caddy  (no seaweedfs)
```

---

## 4. Start, health, parse cache, smoke runs

Do the steps in this order: start -> health/ready -> parse-cache copy -> runner.

### 4.1 Start

```bash
cd ~/incubrix-ps2-editor
dc up -d --build            # first build: several minutes (ffmpeg, Python deps, the embedding model)
dc ps                       # api, worker, postgres, redis healthy; caddy running
```

### 4.2 Health and ready

On the server (it checks that the containers can reach S3 with the role):

```bash
dc exec api python -c "import boto3; print(boto3.client('s3').head_bucket(Bucket='$(grep ^S3_BUCKET= .env | cut -d= -f2)')['ResponseMetadata']['HTTPStatusCode'])"
# 200. A NoCredentialsError means the metadata hop limit is still 1 (step 1.4).
```

From the laptop:

```bash
curl -fsS https://<eip>.sslip.io/health   # {"status":"ok"}
curl -fsS https://<eip>.sslip.io/ready    # {"status":"ready","checks":{"database":"ok","redis":"ok","storage":"ok"}}
```

If the first HTTPS call fails, Caddy is probably still getting the certificate. Run `dc logs caddy` and look for
`certificate obtained successfully`.

### 4.3 Copy the parse cache (before any runner run)

Cache key = sha256(instruction + context hash) (`app/parser/cache.py`). There is no model name in it, so rows
the laptop made with 120b are valid for 20b here. The table already exists, because the API creates it at startup (`create_all`).

On the **laptop**, in the repo, with the dev stack up:

```bash
docker compose exec -T postgres pg_dump -U incubrix -d incubrix \
  --data-only --table=llm_parse_cache --inserts --on-conflict-do-nothing > llm_parse_cache.sql
grep -c '^INSERT' llm_parse_cache.sql
scp -i <key.pem> llm_parse_cache.sql ubuntu@<eip>:~/
```

On the **server**:

```bash
cd ~/incubrix-ps2-editor
dc exec -T postgres psql -U incubrix -d incubrix -v ON_ERROR_STOP=1 -q < ~/llm_parse_cache.sql
dc exec -T postgres psql -U incubrix -d incubrix -tAc 'SELECT count(*) FROM llm_parse_cache'   # = the grep count above
rm ~/llm_parse_cache.sql
```

`--on-conflict-do-nothing` makes the restore safe to run again.

**A cached row is used when the instruction and its context match.** The context
(`app/engine/apply.py:196` `build_context`, hashed by `app/parser/cache.py:17` `context_version`) holds only the
current edited length, the captions (id and text), the past edits (id, instruction, on/off) and the set of
speaker labels. It holds **no transcript words or word times**, so the server's own Deepgram run of the same
video normally gives the same keys: cache hits are expected. The real risks are a different set of speaker
labels (diarization found another speaker) or a different probed length; either changes every key of that
session. The row count below is how to confirm.

### 4.4 Runner from the laptop

No sample video goes on the server. The runner uploads `samples/me_1speaker.mp4` itself. All three sessions use
that one video, so it is transcribed once and the other two reuse it.

**Groq budget before a live run.** worked_example has 8 steps, hard_03 has 8 and hard_06 has 4. Worst case, with no cache hits, that is about
**20 LLM calls** on `gpt-oss-20b`. With full cache hits it is 0. Check the day's remaining budget first.

Fetch the prod token into a local file, never onto the screen. The runner reads `API_TOKEN` from the environment
before it looks at the laptop's own `.env` with the dev token:

```bash
ssh -i <key.pem> ubuntu@<eip> "grep '^API_TOKEN=' ~/incubrix-ps2-editor/.env | cut -d= -f2-" > ~/.incubrix-prod-token
chmod 600 ~/.incubrix-prod-token
```

**Watch for cache hits** in a second terminal while the first session starts. A miss writes a new row:

```bash
ssh -t -i <key.pem> ubuntu@<eip> "cd ~/incubrix-ps2-editor && watch -n 2 \"docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres psql -U incubrix -d incubrix -tAc 'SELECT count(*) FROM llm_parse_cache'\""
```

- If the count does not change during the first instruction, it was a cache hit.
- If it goes up by 1, it was a fresh Groq parse, which means the prod transcript differs from the laptop's. Stop the runner (Ctrl-C) and
  decide whether today's Groq budget covers about 20 parses before you go on.
- After a render, the manifest says the same thing. Its LLM `used` block (calls and tokens for the session) shows 0 calls
  when every instruction was a hit.

Then the three sessions, from the repo root on the laptop:

```bash
export API_TOKEN="$(cat ~/.incubrix-prod-token)"
python -m runner sessions/worked_example.yaml --base-url https://<eip>.sslip.io
python -m runner sessions/hard_03.yaml        --base-url https://<eip>.sslip.io
python -m runner sessions/hard_06.yaml        --base-url https://<eip>.sslip.io
unset API_TOKEN
```

Results go to `results/<run_id>/` on the laptop, as for local runs.

### 4.5 Cold start (record it)

Cold start is the first request after a restart, including loading the embedding model. Measure it once after
the stack has been up:

```bash
# server
sudo reboot
```

```bash
# laptop: start this as soon as the reboot command returns
time (until curl -fsS https://<eip>.sslip.io/ready > /dev/null 2>&1; do sleep 1; done)
```

Then time the first instruction of a session. It loads the ONNX embedder in the worker. For example, run
`time python -m runner sessions/hard_06.yaml --base-url https://<eip>.sslip.io` (with `API_TOKEN` exported as above)
and compare it with a second run straight after.

| Date | Commit | Reboot -> `/ready` 200 | First session (cold) | Same session (warm) |
|---|---|---|---|---|
| 2026-10-20 | 574aa7d | 26.5 s | hard_06: 109 s, first instruction 1,287 ms | hard_06: 91 s, instructions 434-494 ms |

Both session times are mostly the 410 MB upload from India to Sydney (78.4 s cold, 67.2 s warm, about 5-6 MB/s);
the cold cost itself is about 0.85 s on the first instruction while the worker loads its models. Every instruction
answered inside `INSTRUCTION_WAIT_S` (200, no polling). Both runs used cached parses: 0 Groq calls.

### 4.6 First live runs (2026-10-20, gpt-oss-20b)

| Session | Result | Fresh Groq parses | Note |
|---|---|---|---|
| worked_example | PASS | 0 (all 8 from the copied cache) | edits identical to local runs; only `transcript_sha256` differs (the server's own Deepgram run) |
| hard_03 | FAIL step 7 | 3 | "Add a caption at 5:00": 20b answers `NOT_AN_EDIT` "Missing caption text", expected `OUT_OF_RANGE`; one 429 on the way, retried |
| hard_06 | FAIL step 3 | 3 | the three-part instruction: 20b leaves "speed up 10x" without a target, so `NOTHING_TO_TARGET`, expected `SPEED_OUT_OF_LIMITS`; nothing applied, part 3 named (all-or-nothing held) |

The two failures are fresh 20b readings of steps with no matching cached parse, not deployment faults.
**Those 20b parses are now in the cache**, and the cache key holds no model name, so they replay even after a
switch to 120b. Delete them before re-testing on 120b (see the note in 2.4).

---

## 5. Uptime check and logs

### 5.1 External uptime monitor (free)
UptimeRobot (free plan): Add New Monitor -> HTTP(s) -> URL `https://<eip>.sslip.io/health`, interval 5 min, alert to your
email. Use `/health`, not `/ready`. `/ready` makes an S3 HEAD request on every probe, and a slow dependency
should not page you as "down".

### 5.2 Logs
Every line is one JSON object. Request and job lines carry `correlation_id`, which is the `X-Correlation-Id` of the request
(the header on every response, and `details.correlation_id` in an `INTERNAL_ERROR`).

```bash
cd ~/incubrix-ps2-editor
dc logs -f --tail 100 api worker                         # follow
dc logs --since 1h caddy                                 # TLS and proxy
dc logs --no-log-prefix api worker | grep -F '<correlation-id>'
dc logs --no-log-prefix api worker | grep -F '"level": "ERROR"'   # errors only
docker system df                                         # disk used by images, volumes, build cache
df -h /
```

To find a request's id from the laptop: `curl -sS -D - -o /dev/null https://<eip>.sslip.io/health | grep -i x-correlation-id`.

---

## 6. Update

```bash
cd ~/incubrix-ps2-editor
git rev-parse HEAD > ~/last-good-commit      # the commit that works now
git pull --ff-only
dc up -d --build
dc ps
curl -fsS https://<eip>.sslip.io/ready       # from the laptop: the 4.2 checks
```

Then run one short session from the laptop (hard_06, 4 steps, cached).

**Rollback** to the last good commit:

```bash
cd ~/incubrix-ps2-editor
git checkout "$(cat ~/last-good-commit)"
dc up -d --build
```

Go back to the branch once a fix is pushed: `git checkout main && git pull --ff-only && dc up -d --build`.
Data survives both directions. Postgres, Redis and Caddy live in named volumes, and the videos live in S3. `create_all`
only adds tables, so a rollback cannot drop data either.

---

## 7. 15-minute recovery

**Instance rebooted.** Nothing to do. Docker starts at boot, and `restart: unless-stopped` brings every container back.
The Elastic IP stays. Check: `dc ps`, then `/ready`.

**A container is down.**

```bash
dc ps -a                       # which one, and its exit code
dc logs --tail 200 <service>   # why
dc up -d <service>             # start it again (or: dc restart <service>)
```

An exit code of 137 means the container ran out of memory. That is usually a large intake. See "Known limits", then `free -h`.

**Disk full** (`df -h /` near 100 %, Postgres refusing writes):

```bash
docker builder prune -af       # old build layers: usually the biggest item
docker image prune -af         # images no container uses
docker system df
sudo journalctl --vacuum-size=200M
```

Container logs are already capped by the override. Never run `docker volume prune` or `docker compose down -v`: that
deletes the Postgres volume. If the disk is still too small, EC2 -> Volumes -> Modify to a larger size, then on the server
`sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1`.

**Groq quota exhausted.** When the daily token limit is reached, Groq answers HTTP 429. The client waits once,
retries the same model, and gives up. The engine turns that into an **answer**, not an error
(`app/engine/apply.py:228`): POST `.../instructions` returns HTTP 200 (or 202, and the job ends `succeeded`), and the
answer has `status: rejected`, `code: PROVIDER_UNAVAILABLE` and the summary "The language model service is busy,
down or refused the request. Try again later." The answer has no `retryable` field; the code is the signal (the
runner waits it out and resends, `--busy-retries`). Nothing in the session changes. The registry's
**503** envelope (`retryable: true`) is only for an instruction job that *fails* with this code, which no code path
in `app/` raises today. Which limit was hit (per minute or per day) is not logged: Groq says it only in the 429
body ("tokens per day (TPD) ... Used N"), which the client does not keep. What to do:
- Instructions already in the parse cache keep working, because they make no Groq call.
- Wait for the daily reset (Groq's limits page shows when).
- Or point `LLM_MODEL` (and `LLM_FALLBACK_MODEL`) at a model whose daily bucket is not empty, then run `dc up -d api worker`.
  Each model has its own daily bucket.

**Full rebuild on a new instance.** Do step 1.4 (same role, same SG, hop limit 2) and step 1.5 (re-associate the same Elastic IP
with the new instance, so `<eip>` and the certificate name stay the same). Then do all of step 2 (new deploy key, and delete the old one on GitHub),
4.1, 4.2 and 4.3.
- **Videos and results survive**, because they are in S3.
- **Postgres does not.** Sessions, history, jobs and the parse cache live in the instance's `pgdata` volume. This guide does
  not back it up, so a new instance starts with an empty database: the review's sessions are gone, and the
  parse cache comes back from the laptop (4.3).
- If that matters during the review, take a dump to the laptop now and then:
  `ssh -i <key.pem> ubuntu@<eip> "cd ~/incubrix-ps2-editor && docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres pg_dump -U incubrix -d incubrix" > prod-$(date +%F).sql`

---

## 8. Cost (ap-southeast-2, on-demand)

Instance and disk rates are from the AWS Pricing API on 2026-10-20; the rest are approximate. Check the AWS pricing
pages (EC2 On-Demand, EBS, VPC public IPv4, S3) before relying on them.

| Item | Rate | Per day | Per week | Per month (730 h) |
|---|---|---|---|---|
| m7i-flex.large, Linux | $0.1197 / h | $2.87 | $20.11 | $87.38 |
| 30 GiB gp3 | $0.096 / GiB-month | $0.09 | $0.66 | $2.88 |
| Public IPv4 (the Elastic IP, attached) | $0.005 / h | $0.12 | $0.84 | $3.65 |
| S3 Standard, ~10 GB stored | ~$0.025 / GB-month | <$0.01 | <$0.10 | ~$0.25 |
| S3 requests (PUT/GET at review volume) | ~$0.0055 / 1k PUT | ~$0 | ~$0 | <$0.50 |
| Data out to the internet (download links) | first 100 GB/month free, then ~$0.114 / GB | | | usually $0 |
| **Total** | | **~$3.10** | **~$21.70** | **~$94** |

Mumbai would be about $18.40 a week; Sydney is the price of the region lock (see the top of this guide).
Check under Billing -> Credits, in the organization's management account, that the free-plan credit still applies:
in an organization, billing and credits move to the management account. Stopping the instance stops the instance
charge only. The disk and the Elastic IP are still billed while it is stopped.
The $60 budget warns you mid-month. A full month 24/7 (~$94) passes the $85 alert, so stop or downsize before then.

---

## 9. Known limits (copy into REPORT.md, under "what does not work")

- **Uploads are capped at 1 GiB on the server, because storage does not stream.** The intake worker reads the whole
  original into memory to store it (`app/jobs/intake.py: _store_original`), and the render reads it back the same way
  (`app/jobs/render.py`, `store.get_bytes`). That stays true until ObjectStore gets `put_file` / `get_to_path`.
  On an 8 GiB instance, 1 GiB keeps the worker's peak at about 2–3 GiB, and the 2 GB swapfile is insurance, not headroom. A
  60-minute 1080p video (about 1.5–2.5 GB) has to be re-encoded (for example to 720p, about 2 Mbps) to fit.
  The 60-minute latency measurement (O2) runs on the laptop, not on this server.
- **There is no fallback on a daily-limit 429.** The fallback model covers bad output only. Prod runs 120b, so when its
  daily quota is spent, uncached instructions are rejected with `PROVIDER_UNAVAILABLE` until the reset (see 2.4).
- **Postgres has no backups on the server** (step 7). S3 objects are kept, but the database is a single volume.
- **Download links can expire before `RESULT_LINK_EXPIRES_S`.** They are signed with the instance role's temporary
  credentials, and a link dies when the credentials that signed it expire. Ask for a fresh link.
