FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SPOND_STATE_DIR=/app/state \
    SPOND_HTTP_HOST=0.0.0.0 \
    SPOND_HTTP_PORT=8080 \
    SPOND_READ_ONLY=true
RUN mkdir -p /config /app/state && chown -R 10001:10001 /app /config
USER 10001
EXPOSE 8080
CMD ["spond-assistant", "mcp", "http"]
