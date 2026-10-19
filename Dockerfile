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

COPY app ./app
COPY schemas ./schemas
COPY README.md CLAUDE.md .env.example docker-compose.yml Makefile openapi.yaml ./
COPY scripts ./scripts
COPY runner ./runner
COPY docs ./docs
COPY testpack ./testpack
COPY tests ./tests

# No CMD: docker-compose sets the command for api and worker.
