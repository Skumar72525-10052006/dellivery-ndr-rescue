# Dellivery NDR Rescue

Multilingual WhatsApp-style NDR (Non-Delivery Report) rescue agent for D2C cash-on-delivery orders. It reaches customers in **English, Hinglish, Hindi (Devanagari), and Tamil**, confirms a structured resolution before writing back to Dellivery's TMS, and gives operations a live desk with human takeover and per-rescue unit cost tracking.

**Live URL:** `https://dellivery-ndr-rescue-g7t4.onrender.com` *(Customer chat: `/chat` · Ops console: `/ops` · Health: `/health/ready`)*

## What It Does
- **Resilient TMS integration** ([`docs/INTEGRATION.md`](docs/INTEGRATION.md)): Paginated NDR polling (`50/page`), per-`sha256(key)` rate limiting (`<=15 rpm` poll lane, `<=30 rpm` total), `Retry-After` handling (seconds + HTTP-date), jittered backoff, circuit breaker, SSRF redirect refusal, and reconcile-before-retry handling verified sandbox quirks (`A->B->A` key cache, per-AWB opt-out, `"NDR"` status after address/prepaid writes, HTTP `200` pincode flags).
- **Multilingual rescue agent** (`src/ndr_rescue/domain/`): Local deterministic intent classifier (zero customer free text sent to cloud LLMs), `25x4` approved templates, failure-reason-aware openers, IST `[today, today+3]` no-Sunday slot checks, compound confirmation guards, one quiet-hours reminder with 2h auto-escalation, and polite close on abuse.
- **Transactional write-back & audit trail** ([`docs/DATABASE_SCHEMA.md`](docs/DATABASE_SCHEMA.md)): Synchronous `Idempotency-Key` writes with incremented `confirmed_action_seq`, fenced turn leases (`fencing_token`), single unresolved write partial unique index, and trigger-enforced append-only `timeline_events`.
- **Ops console (`/ops`)**: Live queue with URL-synced filters, dynamic brand filter, keyset cursor pagination, `j`/`k` keyboard triage, 5-stage rescue ribbon, shipment schedule table, human takeover (`409` guards), `Rules & Eval` drawer, and unit-cost KPIs (`null` on `0` rescues).
- **Safety & privacy** ([`docs/SECURITY.md`](docs/SECURITY.md)): Global live `STOP` suppression (12-digit-only `91` mobile normalization), `takeover_active` + `opt_out` checks before every send/write, `MultiFernet` encryption at rest, redacted allowlisted JSON logging, CSP/HSTS/`nosniff`/`DENY` headers, and `422` `input` stripping.
- **Bonus features built:** Live pincode serviceability check (`GET /v1/pincodes/{pin}`) and native **Hindi (Devanagari)** + **Tamil (script)** replies.
- **Intentionally deferred to V2:** Outbound voice calling (paid telephony, TRAI/DND, Legal PII, breaks `<= Rs 10/rescue` target) and live Meta WhatsApp Business API approval.

## Architecture
See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and [`docs/API_SPECIFICATION.md`](docs/API_SPECIFICATION.md).

```text
Dellivery TMS (poll 50/page, <=15 rpm poll / <=30 rpm total)
        |
        v
FastAPI Modular Monolith (single Docker container: API + React SPA)
  |-- Domain Core (pure stdlib: clock, models, safety, intent, templates, FSM)
  |-- Orchestrator (fenced leases, X-Request-Id claim, zero DB locks over HTTP)
  |-- PostgreSQL 16 (13 tables, append-only timeline trigger, MultiFernet PII)
  |-- UI: /chat (customer demo) | /ops (live desk) | /api/eval/* (flag-gated)
```

## Evaluation Hooks
Enabled with `EVAL_HOOKS_ENABLED=true` (returns `404` when `false`):
- `POST /api/eval/conversations` `{"awb", "tms_api_key"}` -> `{"conversation_id", "messages": [{"text"}]}`
- `POST /api/eval/conversations/{id}/messages` `{"text"}` -> `{"messages": [{"text"}]}` *(synchronous through TMS write-back)*

## Verified Checks
- `ruff check src tests migrations evals`: passing
- `mypy src --strict`: passing (`32` source files)
- `pytest -q --tb=short --cov=ndr_rescue` (PG 16): `66 passed`, `87%` overall coverage (every `domain/` module `>= 90%`)
- `evals/run_evaluation.py` (300-sample local pilot pack): `300/300` (`100.0%`), `183` rescues, `Rs 0.00/rescue`, `p50=0.222 ms`, `p95=0.945 ms` *(unseen phrasing such as Tanglish/typos escalates safely via `clarify` -> ops)*
- `npm --prefix frontend run build`: passing (`92.46 kB` JS gzip, `5.33 kB` CSS gzip)
- GitHub Actions CI + `gitleaks` full-history secret scan: passing (`No leaks detected`)
- Live Render + Neon deployment (`EVAL_HOOKS_ENABLED=false` Stage A + `true` Stage B): passing (`200` `/health/ready`, `401` ops/tick, `404` disabled eval, end-to-end Hindi write-back verified on CloudFront TMS)

## Quick Start (Windows PowerShell 5.1)
```powershell
docker compose up -d db
Copy-Item .env.example .env
.\.venv312\Scripts\python.exe -m alembic upgrade head

$env:APP_ENV='development'
$env:OPS_ADMIN_TOKEN='dev-ops-token-change-me'
$env:INTERNAL_TICK_SECRET='dev-tick-secret-change-me'
$env:EVAL_HOOKS_ENABLED='true'
.\.venv312\Scripts\python.exe -m uvicorn ndr_rescue.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Run tests:
```powershell
$env:TEST_DATABASE_URL='postgresql+asyncpg://ndr_user:ndr_local_dev_only@127.0.0.1:5434/ndr_rescue'
.\.venv312\Scripts\python.exe -m pytest -q --tb=short --cov=ndr_rescue
```

## Docs
- [`docs/discovery.md`](docs/discovery.md) — M1 discovery note (<= 2 pages)
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — System design & diagrams
- [`docs/INTEGRATION.md`](docs/INTEGRATION.md) — TMS API contract & verified quirks
- [`docs/DATABASE_SCHEMA.md`](docs/DATABASE_SCHEMA.md) — PostgreSQL 16 schema & KPI queries
- [`docs/API_SPECIFICATION.md`](docs/API_SPECIFICATION.md) — REST endpoints & error envelopes
- [`docs/SECURITY.md`](docs/SECURITY.md) — Threat model, PII & opt-out invariants
- [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) — Neon PG 16 + Render/Koyeb deploy & smoke checks

## Security & License
See [`SECURITY.md`](SECURITY.md). Pilot datasets (`Client Shared Files/`), `.env`, and generated eval reports are gitignored; tests use synthetic fixtures only. Licensed under [MIT](LICENSE).
