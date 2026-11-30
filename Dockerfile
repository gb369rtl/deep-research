# syntax=docker/dockerfile:1
# The deep-research web app. `docker compose up --build` runs it with PostgreSQL;
# with no search or model key set it starts the demo (invented corpus, scripted models).
#
# With PUBLIC_MODE=1 the same image serves the hosted version on port 8000 alone:
# visitors bring their own Anthropic key (or use the stand-in), each session lives
# in memory and is deleted after 30 minutes idle, and no database server is needed.
#   docker run -d -p 127.0.0.1:8001:8000 -e PUBLIC_MODE=1 --memory 600m --read-only --tmpfs /tmp deep-research:dev
# Builds for linux/amd64 and linux/arm64 (CI builds both).
FROM python:3.14.10-slim-trixie

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2

WORKDIR /app

# Dependencies first, so a change to the code does not reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

RUN useradd --system --create-home --uid 10001 research
USER research
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

CMD ["deep-research", "serve", "--host", "0.0.0.0", "--port", "8000", "--demo-without-keys"]
