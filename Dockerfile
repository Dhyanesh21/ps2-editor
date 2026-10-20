# syntax=docker/dockerfile:1
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

# Dependencies first so this layer is cached until pyproject.toml changes.
# The stub package lets the editable install resolve before the code is copied.
COPY pyproject.toml ./
RUN mkdir app && touch app/__init__.py \
    && pip install --no-cache-dir -e ".[dev]"

# all-MiniLM-L6-v2 for topic search (ADR-0011), pinned to one revision and checked by sha256,
# so the worker never downloads at runtime.
ARG MINILM_REV=1110a243fdf4706b3f48f1d95db1a4f5529b4d41
RUN python - <<'PY'
import hashlib, os, pathlib, urllib.request
rev = os.environ["MINILM_REV"]
base = f"https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{rev}/"
want = {
    "onnx/model.onnx": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
}
out = pathlib.Path("/models/all-MiniLM-L6-v2")
out.mkdir(parents=True, exist_ok=True)
for name, sha in want.items():
    data = urllib.request.urlopen(base + name, timeout=120).read()
    assert hashlib.sha256(data).hexdigest() == sha, f"{name}: sha256 mismatch"
    (out / pathlib.Path(name).name).write_bytes(data)
PY

COPY app ./app
COPY schemas ./schemas
COPY README.md CLAUDE.md .env.example docker-compose.yml Makefile openapi.yaml ./
COPY scripts ./scripts
COPY runner ./runner
COPY sessions ./sessions
COPY docs ./docs
COPY testpack ./testpack
COPY tests ./tests

# No CMD: docker-compose sets the command for api and worker.
