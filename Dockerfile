FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git gosu && rm -rf /var/lib/apt/lists/*

# Docker CLI for DooD (Docker-outside-of-Docker) via mounted host socket
COPY --from=docker:latest /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /workspace/agentic_variant_generation

COPY pyproject.toml uv.lock ./
RUN pip install uv && uv sync --frozen --no-dev && chmod -R a+rw .venv

COPY agents/ ./agents/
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
    && chmod +x /entrypoint.sh

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uv", "run", "python", "main.py"]