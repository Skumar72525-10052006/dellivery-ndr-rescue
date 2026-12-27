# 3-stage single-container Dockerfile: Vite SPA + Python 3.12 FastAPI (--workers 1, non-root)
FROM node:22-slim AS frontend-builder

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS python-builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src/ ./src/

RUN pip install --upgrade pip \
    && pip wheel --wheel-dir /wheels .

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --create-home --home-dir /app appuser

WORKDIR /app

COPY --from=python-builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl \
    && rm -rf /wheels

COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY --from=frontend-builder /frontend/dist ./frontend/dist

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health/live', timeout=3)" || exit 1

# Pinned to --workers 1 so per-key in-memory rate limits stay authoritative on Day 1.
# Note: main.py resolves /app/frontend/dist automatically for single-container SPA serving.
CMD ["sh", "-c", "uvicorn ndr_rescue.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
