FROM python:3.12-slim

WORKDIR /workspace/agentic_variant_generation

COPY pyproject.toml uv.lock ./
RUN pip install uv && uv sync --frozen --no-dev && chmod -R a+rw .venv

COPY agents/ ./agents/
COPY models/ ./models/
COPY tools/ ./tools/
COPY utils/ ./utils/
COPY system_prompts/ ./system_prompts/
COPY resources/ ./resources/
COPY evaluation/ ./evaluation/
COPY pipeline.toml main.py ./

CMD ["uv", "run", "python", "main.py"]