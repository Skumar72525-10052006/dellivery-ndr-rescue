# Deployment Guide

- **Live URL:** `https://dellivery-ndr-rescue-g7t4.onrender.com` (Render Singapore Free + Neon PostgreSQL 18.7 Singapore)
- **Verified (`2026-12-27`):** Stage A (`health_ready 200`, `ops/tick 401`, `eval 404`, CSP/HSTS/`nosniff`/`DENY` live) and Stage B (disposable Hindi NDR `REATTEMPT_SCHEDULED` confirmed directly on CloudFront TMS + `/api/ops` projection synced + `/internal/tick 200`).

## 1. Database Setup (Neon PostgreSQL 16)
1. Provision a PostgreSQL 16 database on Neon.
2. Copy the **pooled** connection string (`-pooler`) -> `DATABASE_URL` (`postgresql+asyncpg://...?ssl=require`).
3. Copy the **direct** connection string -> `DATABASE_URL_DIRECT`.
4. Run migrations against the direct URL:
   ```powershell
   $env:DATABASE_URL_DIRECT='<neon-direct-asyncpg-url>'
   .\.venv312\Scripts\python.exe -m alembic upgrade head
   ```

## 2. Container Deploy (Render / Koyeb)
- Build context: repo root using [`Dockerfile`](../Dockerfile).
- Start command: `uvicorn ndr_rescue.main:app --host 0.0.0.0 --port $PORT --workers 1` *(keep `--workers 1` with the in-memory per-key limiter)*.
- Health check path: `/health/ready` (`200` when DB responds, `503` otherwise).
- Required environment variables:
  - `APP_ENV=production`
  - `DATABASE_POOL_MODE=external`
  - `DATABASE_URL` (pooled Neon URL)
  - `FIELD_ENCRYPTION_KEYS` (Fernet key; comma-separated for rotation)
  - `PHONE_HASH_PEPPER` (`>= 16` chars)
  - `OPS_ADMIN_TOKEN` (`>= 16` chars)
  - `INTERNAL_TICK_SECRET` (`>= 16` chars)
  - `LLM_ENABLED=false`
  - `EVAL_HOOKS_ENABLED=false` (Stage A) -> `true` (Stage B grading)

## 3. Two-Stage Smoke Verification
- **Stage A (`EVAL_HOOKS_ENABLED=false`):**
  1. `GET /health/ready` -> `200 {"status":"ok"}`
  2. `GET /api/ops/conversations` (no token) -> `401`
  3. `POST /internal/tick` (no token) -> `401`
  4. `POST /api/eval/conversations` -> `404`
  5. Confirm HTTPS + `Content-Security-Policy`, `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`.
- **Stage B (`EVAL_HOOKS_ENABLED=true`):**
  1. Create a disposable sandbox tenant (`POST /v1/sandbox/tenants`) and NDR (`POST /v1/sandbox/ndr`).
  2. Run `POST /api/eval/conversations` and `.../messages` through a confirmed write-back.
  3. Verify `GET /v1/shipments/{awb}` reflects the updated schedule/state and discard the disposable key.

## 4. Background Tick (Optional Live Polling / Reminders / Reconcile)
Schedule an external cron job to call `POST /internal/tick` every `5-15` minutes with `Authorization: Bearer <INTERNAL_TICK_SECRET>`.
