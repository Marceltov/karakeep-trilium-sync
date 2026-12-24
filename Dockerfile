# karakeep-trilium-sync: copies Karakeep bookmarks into Trilium notes.
#
# Multi-stage: resolve dependencies into a venv with uv in the builder, then
# ship only the venv + script on a plain python-slim runtime.

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

# Use the image's system CPython, so the venv references /usr/local/bin/python3.12,
# which also exists in the runtime image.
ENV UV_PYTHON_PREFERENCE=only-system \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY karakeep_sync.py html_sanitizer.py ./

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# Runs as nobody: the sync needs no files, only the network.
USER 65534:65534

# The webhook endpoint, when WEBHOOK_URL is set.
EXPOSE 8090

# All configuration is via environment variables (see README).
CMD ["python", "karakeep_sync.py"]
