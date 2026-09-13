FROM python:3.12-slim

# CodeQL powers deterministic code retrieval (graph/code_retriever_node.py).
ARG CODEQL_VERSION=2.27.0
ENV CODEQL_DIST=/opt/codeql \
    PATH="/opt/codeql:${PATH}" \
    HOME=/opt/codeql-home

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git gosu patch unzip \
    && rm -rf /var/lib/apt/lists/*

# `codeql pack install` runs again at query time, after entrypoint.sh drops to
# PIPELINE_UID via gosu (which keeps HOME) - so the pack cache must be shared.
RUN mkdir -p /opt/codeql-home \
    && curl -fsSL -o /tmp/codeql.zip \
    "https://github.com/github/codeql-cli-binaries/releases/download/v${CODEQL_VERSION}/codeql-linux64.zip" \
    && unzip -q /tmp/codeql.zip -d /opt \
    && rm /tmp/codeql.zip \
    && codeql version \
    && codeql pack download codeql/python-all

# Docker CLI for DooD (Docker-outside-of-Docker) via mounted host socket
COPY --from=docker:latest /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN pip install uv && uv sync --frozen --no-dev && chmod -R a+rw .venv

COPY candidate_retrieval/ ./candidate_retrieval/
RUN codeql pack install candidate_retrieval/codeql_pack/python

COPY graph/ ./graph/
COPY models/ ./models/
COPY tools/ ./tools/
COPY utils/ ./utils/
COPY system_prompts/ ./system_prompts/
COPY resources/ ./resources/
COPY evaluation/ ./evaluation/
COPY pipeline.toml main.py ./
COPY entrypoint.sh /entrypoint.sh

RUN mkdir -p logs workspace evaluation/results \
    && chmod +x /entrypoint.sh \
    && chmod -R a+rwX /opt/codeql-home

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uv", "run", "python", "main.py"]