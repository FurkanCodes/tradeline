# One image for the API + web console, the worker and the MCP server; the command picks the role.

# ---- the React console ------------------------------------------------------------------
FROM node:24-slim AS console
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build -- --outDir /console --emptyOutDir

# ---- the Python app ---------------------------------------------------------------------
FROM python:3.12-slim AS app

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    TRADELINE_DATA_DIR=/data
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY evals ./evals
COPY --from=console /console ./src/tradeline/web/static
RUN uv sync --frozen --no-dev

# /data holds generated secrets (JWT, encryption key) shared by every container through a volume.
RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown -R app /app /data
USER app
ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=6 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1
CMD ["tradeline", "serve", "--host", "0.0.0.0", "--port", "8000"]
