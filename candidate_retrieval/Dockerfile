# Candidate retrieval pipeline with CodeQL CLI.
# LLM steps call Ollama at runtime (not bundled); point OLLAMA_BASE_URL at the host or compose service.

FROM python:3.12-slim

ARG CODEQL_VERSION=2.27.0
ARG SCORECARD_VERSION=5.5.0
# UV_NO_SYNC: the venv is synced --no-dev at build time; `uv run` would fetch the dev group on every start.
ENV CODEQL_DIST=/opt/codeql \
    PATH="/opt/codeql:${PATH}" \
    PYTHONUNBUFFERED=1 \
    UV_NO_SYNC=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    default-jdk-headless \
    unzip \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL -o /tmp/codeql.zip \
    "https://github.com/github/codeql-cli-binaries/releases/download/v${CODEQL_VERSION}/codeql-linux64.zip" \
    && unzip -q /tmp/codeql.zip -d /opt \
    && rm /tmp/codeql.zip \
    && codeql version \
    && codeql pack download codeql/python-all \
    && codeql pack download codeql/java-all

# Scores repositories missing from deps.dev's Scorecard data; needs GITHUB_AUTH_TOKEN at run time.
RUN curl -fsSL "https://github.com/ossf/scorecard/releases/download/v${SCORECARD_VERSION}/scorecard_${SCORECARD_VERSION}_linux_amd64.tar.gz" \
    | tar -xz -C /usr/local/bin scorecard \
    && scorecard version

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv \
    && uv sync --frozen --no-dev \
    && chmod -R a+rw .venv

COPY candidate_retrieval/ ./candidate_retrieval/
RUN codeql pack install candidate_retrieval/codeql_pack/python \
    && codeql pack install candidate_retrieval/codeql_pack/java
COPY graph/ ./graph/
COPY models/ ./models/
COPY tools/ ./tools/
COPY utils/ ./utils/
COPY system_prompts/ ./system_prompts/

RUN mkdir -p /workspace /app/codeql_analysis

VOLUME ["/workspace"]

ENTRYPOINT ["uv", "run", "python", "-m", "candidate_retrieval.main"]
CMD ["--help"]
