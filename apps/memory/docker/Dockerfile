FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY apps/memory/pyproject.toml apps/memory/uv.lock apps/memory/README.md ./
# The modal extra keeps the worker in parity with `make memory-build`.
RUN uv sync --no-dev --frozen --extra modal

COPY apps/memory/src/ src/
COPY sources/ sources/

ENV PYTHONPATH=/app/src
