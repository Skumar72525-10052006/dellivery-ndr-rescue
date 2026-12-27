# System Architecture (`docs/ARCHITECTURE.md`)

**Architecture Style:** **Modular Monolith** with **Hexagonal (Ports & Adapters)** boundaries inside one deployable backend service. Keeps 5-day delivery fast, transactional guarantees local, and external integrations (TMS, Postgres, optional Redis, future WhatsApp/LLM) cleanly replaceable.

**Owning Companion Docs:** [docs/INTEGRATION.md](INTEGRATION.md) (live TMS contracts) · [docs/DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) (PostgreSQL 16 DDL) · [docs/API_SPECIFICATION.md](API_SPECIFICATION.md) (REST contracts) · [docs/SECURITY.md](SECURITY.md) (threat model & invariants).

---

## 1. C4 Level 1 — System Context

```mermaid
flowchart LR
    CUST["COD Customer (Web Chat: EN / HI / Hinglish / TA)"]
    OPS["Ops Desk & Head of Ops (Live Console)"]
    GRADER["Automated Eval Grader (/api/eval/*)"]
    CRON["External Cron / Tick Trigger"]
    SYS["Dellivery NDR Rescue"]
    TMS["Dellivery Mock TMS API (CloudFront)"]

    CUST <-->|"WhatsApp-style chat"| SYS
    OPS <-->|"Queue, timeline, takeover, KPIs"| SYS
    GRADER <-->|"Start conv & send turns (sync)"| SYS
    CRON -->|"POST /internal/tick"| SYS
    SYS <-->|"Poll 50/page, pincode, opt-out, write-backs"| TMS
```

---

## 2. C4 Level 2 — Container Diagram

```mermaid
flowchart TB
    subgraph ClientTier["Browser / External Callers"]
        SPA["Chat & Ops SPA (React + Vite + TS)"]
        EVAL["Eval Harness / Grader"]
    end

    subgraph Backend["Single Portable Backend Container (FastAPI + uvicorn --workers 1)"]
        API["HTTP Routers (/api/eval/*, /api/ops/*, /api/chat/*, /internal/tick, /health/live, /health/ready)"]
        APP["Application Layer (Orchestrator, Poller, Reminder, Reconciler, Metrics)"]
        DOM["Domain Core (State Machine, Safety Gates, IST Clock, Local Intent, 25x4 Templates)"]
        ADP["Outbound Adapters (TMS Client, PG Repos, MultiFernet Crypto, Rate Limiter, Clock)"]
    end

    subgraph DataTier["Managed Data Tier"]
        PG[("PostgreSQL 16 (Single Source of Truth: Neon/Supabase)")]
        REDIS[("Optional Redis (Multi-Replica 30 rpm Limiter)")]
    end

    TMS["Dellivery TMS API (30 rpm/key)"]

    SPA <-->|"HTTPS JSON (Bearer auth; optional single-container static mount)"| API
    EVAL <-->|"HTTPS JSON (EVAL_HOOKS_ENABLED)"| API
    API --> APP
    APP --> DOM
    APP --> ADP
    ADP <-->|"asyncpg (statement_cache_size=0, pooler-safe)"| PG
    ADP -.->|"optional"| REDIS
    ADP <-->|"httpx AsyncClient + Idempotency-Key + Circuit Breaker"| TMS
```

---

## 3. Hexagonal Boundaries (Dependency Rule: Inward Only)

```text
  Inbound Adapters (FastAPI routers, /internal/tick, CLI eval runner)
           │
           ▼
  Application Layer (use cases + outbound Port interfaces)
           │
           ├──► Domain Core (pure Python: zero HTTP, DB, or framework imports!)
           │     • Conversation state machine & confirmation gate
           │     • Local multilingual intent & address parsers (EN/HI/Hinglish/TA)
           │     • IndianPhone (12-digit 91 guard), Pincode, IST ReattemptWindow
           │     • Opt-out / abuse / no_promise safety rules & 25x4 approved templates
           │     • BrandConfig invariant guard (G2)
           │
           ▼
  Outbound Adapters (implement Ports)
     • TmsGatewayPort       -> HttpTmsClient (prod/sandbox) | StubTmsClient (tests)
     • RepositoryPorts      -> Postgres repos (SQLAlchemy async + asyncpg, statement_cache_size=0)
     • RateLimiterPort      -> PgKeyBucket / SingleWorkerKeyBucket | RedisKeyBucket (optional)
     • CryptoPort           -> MultiFernet + HMAC-SHA256 phone_hash
     • ClockPort            -> SystemIstClock | FrozenClock (tests/evals)
     • IntentClassifierPort -> LocalRuleClassifier (default; NO free text to cloud LLM)
```

> **Composition Root:** One wiring module binds concrete adapters to use cases at startup — zero hidden global singletons.

---

## 4. Critical Dynamic Flows

### 4.1 Synchronous Eval Turn (Confirm → Write → Lost-Response Reconcile)

```mermaid
sequenceDiagram
    participant G as Grader / Customer
    participant API as HTTP Router
    participant DB as PostgreSQL
    participant TMS as Dellivery TMS

    G->>API: POST /api/eval/conversations/{id}/messages {text}
    API->>DB: Short tx: claim request_id (if present) + acquire lease (fencing_token)
    Note over API,DB: DB connection released BEFORE any external HTTP call
    API->>API: Safety & intent rules (STOP > abuse > no_promise > confirm/outcome)
    opt Address pincode provided
        API->>TMS: GET /v1/pincodes/{pin} (check valid AND serviceable)
    end
    alt Customer confirmed new outcome
        API->>DB: Short tx (check fencing_token): revalidate opt_out, takeover, IST slot and city, bump action_seq, insert PENDING_WRITE
        Note over API,TMS: Per-turn HTTP budget < 25s (lease renewed if waiting on Retry-After)
        API->>TMS: POST /v1/shipments/{awb}/... (Idempotency-Key)
        alt Timeout / lost response / 5xx
            API->>TMS: GET /v1/shipments/{awb} (inspect field + timeline, never status != "NDR")
            opt Not yet applied on TMS
                API->>TMS: Retry POST with SAME Idempotency-Key (bounded budget + circuit breaker)
            end
        end
        API->>DB: Short tx (CHECK fencing_token): mark SUCCEEDED + append timeline + insert reply + release lease
    else Non-write turn (clarify / redirect / no_promise / abuse / opt_out)
        API->>DB: Short tx (CHECK fencing_token): persist state/msg/timeline + release lease
    end
    API-->>G: 200 {"messages": [{"text": "..."}]}
```

### 4.2 Reminder Tick & Opt-Out / Takeover Safety
- `POST /internal/tick` (protected by `INTERNAL_TICK_SECRET`) runs four bounded, idempotent steps:
  1. **Poll NDRs (live keys only, never eval keys):** Resume from `polling_state.next_page` (wrapping `null -> 1`), respect persisted `retry_after_until`, keep `<= 15 rpm` poll lane, quarantine malformed rows to `ndr_poll_dead_letter`, deduplicate by `(tenant_scope, ndr_id, attempt_no)`, ignore stale lower `attempt_no`.
  2. **Claim Due Reminders (live only, IST quiet hours `09:00-20:59`):** Single `FOR UPDATE OF c SKIP LOCKED` transaction checks active `lease_until`, `takeover_active`, `tms_opted_out`, terminal TMS status, `opt_out_records` (using `c.tenant_scope` directly with zero double-prefix!), and `24h` staleness cutoff; either records `reminder_sent_at` + inserts the single reminder message **or** clears `reminder_due_at = NULL` with `reminder_skip_reason` (never loops!).
  3. **Reap Stale Claims:** Mark `inbound_requests` stuck in `PROCESSING > 60s` with no active lease as `FAILED` so clients can safely replay.
  4. **Reconcile Stuck Writes:** Scan `write_attempts` in `PENDING_WRITE` / `RECONCILING` (`action_type = 'opt_out'` runs in its own non-blocking lane!), check `GET /v1/shipments/{awb}`, mark `SUCCEEDED`, retry with the **same** `idempotency_key`, or transition to `FAILED` + `ESCALATED_TO_OPS` once max retries (`5`) / max age (`24h`) expire.

---

## 5. Planned Source Layout
*(Scaffolded empty today; populated during implementation.)*
```text
src/ndr_rescue/
├── domain/        # Pure models, value objects, state machine, safety rules, templates
├── application/   # Use cases (orchestrator, poller, reminder, reconciler, metrics) + ports
├── adapters/      # tms_client, postgres_repos, crypto, rate_limiter, clock
├── api/           # FastAPI app factory, eval router, ops router, chat router, internal router
├── config/        # Brand configs (G2 YAML/JSON) + pydantic-settings
└── main.py        # Composition root & lifespan
```

---

## 6. Capacity Estimates, Failure Modes & Scaling Path

### 6.1 Back-of-the-Envelope Load vs. TMS Limit (`system-design`)
- **Single NDR unit of work:** `1` lookup (`?awb=` or `1/50` poll amortized) + `0–1` pincode check + `0–1` write = **1–3 TMS calls** (plus reconciliation `GET` only on timeout/5xx).
- **Full poll of 2,000 open NDRs:** `2,000 / 50 = 40 GETs` → **`~2.7 min`** at our `≤ 15 rpm` polling lane, keeping **`15 rpm`** headroom for urgent writes & pincode checks.
- **300-conversation eval on one `tms_api_key`:** `~300` `?awb=` + `~55` pincode checks + `209` writes + `15` opt-outs ≈ **`~579` TMS calls minimum** (`~19.3 min` at full `30 rpm` per key before retries). **Consequence:** Do not run background polling on an eval tenant key, and batch/pace eval harness runs cleanly per key.
- **Crash-between-steps check (`ddia-systems`):** If the process crashes *after* `TMS POST` commits and *before* the DB marks `SUCCEEDED`, the row remains `PENDING_WRITE` (blocking a 2nd write via partial unique index); the next `/internal/tick` reconciles via `GET /v1/shipments/{awb}` and marks `SUCCEEDED` with zero duplicate POST.

### 6.2 Failure Modes & Blast Radius

| Failure Mode | Containment / Recovery |
|---|---|
| **TMS random 5xx / timeout / lost write response** | Per-key retry + jitter + circuit breaker; `GET /v1/shipments/{awb}` reconciliation before retrying same `Idempotency-Key`; max 1 unresolved fulfillment write/shipment; `opt_out` sync runs in its own non-blocking lane; terminal exit to `FAILED` + `ESCALATED_TO_OPS` |
| **TMS `429` rate limit** | Per-`sha256(tms_api_key)` bucket (`--workers 1` pinned in V1 or Postgres `rate_limit_buckets`); persist `retry_after_until` across ticks; honor `Retry-After` strictly |
| **TMS `A -> B -> A` cached-response trap** | New `confirmed_action_seq` (fenced!) + new `idempotency_key` on every newly confirmed action |
| **TMS per-AWB opt-out gap** | Local `opt_out_records(scope='live', phone_hash)` blocks cross-AWB & key-rotated sends |
| **Container restart / sleep during reminder window** | Zero in-memory timers; `reminder_due_at` + `polling_state` persisted in Postgres, driven by `/internal/tick` w/ IST quiet hours |
| **Concurrent turn / stale worker commit** | Lease + `fencing_token` checked on **both** pre-write and post-write commits; `inbound_requests` PK claimed *before* acting (60s reap) |
| **Redis unavailable *(if enabled)*** | Automatic fallback to Postgres `rate_limit_buckets` / single-worker limiter; correctness never depends on Redis |
| **DB pool exhaustion / PgBouncer prepared statements** | Zero DB locks across HTTP; `statement_cache_size=0` + `NullPool` (or `pool_size=3, max_overflow=2`); split `/health/live` vs `/health/ready` |
| **Rolling deploy / shutdown mid-write** | Graceful `SIGTERM` drain finishes active `<25s` writes; Alembic runs under mutex/advisory lock on direct URL |

**Scaling Beyond Pilot (2,000 Brands):**
1. **Horizontal API replicas:** Enable optional Redis per-key rate limiter; keep DB as single source of truth (already stateless!).
2. **Dedicated worker process:** Move `/internal/tick` steps onto an independent worker container using the exact same `SKIP LOCKED` queries.
3. **Observability:** Attach OpenTelemetry tracing, Prometheus/metrics export, and automated alerting on `write_attempts` stuck in `PENDING_WRITE`, `429` rate, and `opt_out` anomalies.
4. **Channel swap:** Plug a Meta WhatsApp Business API adapter into the same outbound message port without touching domain or state-machine code.

---

## 7. Key Architectural Decisions (Summary — Full ADRs in `planning/DECISIONS.md`)
1. **Modular monolith over microservices:** Fastest safe path for a 5-day pilot with atomic local DB invariants.
2. **PostgreSQL as single authority:** Enforces uniqueness, append-only timeline, reminders, and opt-out suppression without split-brain state.
3. **Local deterministic intent & approved templates by default:** Satisfies strict no-free-text-to-cloud-LLM privacy rule, `₹0` token cost, and zero false promises.
4. **Polling primary, webhooks deferred:** Live TMS docs confirm no `updated_since` param and webhooks drop events; `/webhooks/tms` stays unmounted in V1 until upstream signature contract is verified.
5. **Hexagonal ports & adapters + single-container SPA option:** Lets unit/integration tests run cleanly with `FrozenClock`, stub TMS, and synthetic fixtures; FastAPI can serve `frontend/dist` from the same free container (`0` CORS issues) or separately from a static host.
