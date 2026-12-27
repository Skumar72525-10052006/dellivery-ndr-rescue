# Database Schema (`docs/DATABASE_SCHEMA.md`)

Physical **PostgreSQL 16** schema implementing the live-verified TMS contracts in [docs/INTEGRATION.md](INTEGRATION.md) and architecture in [docs/ARCHITECTURE.md](ARCHITECTURE.md). Hosted on **Neon PostgreSQL 16** (`external` pool mode with `statement_cache_size=0`).

> **Design Standards:** `timestamptz` stored in UTC (convert to `Asia/Kolkata` in app logic) · `text` + `CHECK` constraints (avoid rigid `ENUM` / `varchar(255)`) · `numeric(12,2)` / integer minor units (never `float`) · **zero DB locks held across external HTTP calls** · **transaction-pooler (PgBouncer) safe** (no session-level `pg_advisory_lock`).

---

## 1. Core Tables (DDL Reference)

### 1.1 `brand_configs` (G2 — Subordinate to Safety Invariants)
```sql
CREATE TABLE brand_configs (
    brand_id         text PRIMARY KEY,               -- normalized lowercase slug or 'default'
    display_name     text NOT NULL,
    tone             text NOT NULL DEFAULT 'helpful_concise',
    allowed_actions  jsonb NOT NULL DEFAULT '["reattempt","address_update","prepaid","rto"]'::jsonb,
    languages        jsonb NOT NULL DEFAULT '["en","hi","hinglish","ta"]'::jsonb,
    reminder_hours   integer NOT NULL DEFAULT 2 CHECK (reminder_hours BETWEEN 1 AND 24),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
```
> **Invariant:** `brand_configs` contains **no** columns to disable `opt_out`, `no_promise`, PII rules, Sunday exclusion, or confirmation-before-write.

### 1.2 `shipments` (Synced Projection from TMS)
```sql
CREATE TABLE shipments (
    tenant_scope        text NOT NULL,               -- 'live:<tenant>' or 'eval:<run_key_hash>'
    awb                 text NOT NULL,
    brand_id            text NOT NULL DEFAULT 'default',
    tms_status          text NOT NULL,               -- e.g., NDR, REATTEMPT_SCHEDULED, RTO_CONFIRMED, DELIVERED
    payment_mode        text NOT NULL,               -- COD, PREPAID_PENDING, PREPAID
    cod_amount_inr      numeric(10,2) NOT NULL CHECK (cod_amount_inr >= 0),
    city                text NOT NULL,
    pincode             text NOT NULL CHECK (pincode ~ '^[0-9]{6}$'),
    latest_attempt_no   integer NOT NULL CHECK (latest_attempt_no >= 1),
    tms_opted_out       boolean NOT NULL DEFAULT false,
    address_enc         bytea,                       -- encrypted line1/landmark (never logged)
    customer_name_enc   bytea,                       -- encrypted (never logged or sent to LLM)
    phone_enc           bytea,                       -- encrypted normalized E.164
    phone_last4         text CHECK (phone_last4 ~ '^[0-9]{4}$'), -- safe projection for ops list (avoids N decrypts)
    phone_hash          text NOT NULL,               -- HMAC-SHA256(pepper, normalized_10_digit)
    payment_link_enc    bytea,
    payment_link_sent_at timestamptz,
    next_attempt_date   date,
    next_attempt_slot   text CHECK (next_attempt_slot IN ('morning','afternoon','evening')),
    synced_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_scope, awb)
);

CREATE INDEX idx_shipments_phone_hash ON shipments (phone_hash);
CREATE INDEX idx_shipments_brand_status ON shipments (brand_id, tms_status);
```

### 1.3 `ndr_events` (Deduplicated Polled/Webhook NDR Log)
```sql
CREATE TABLE ndr_events (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_scope       text NOT NULL,
    ndr_id             text NOT NULL,
    awb                text NOT NULL,
    attempt_no         integer NOT NULL CHECK (attempt_no >= 1),
    reason_code        text NOT NULL CHECK (reason_code IN (
                           'CUSTOMER_NOT_REACHABLE','ADDRESS_ISSUE',
                           'FUTURE_DELIVERY_REQUESTED','CUSTOMER_REFUSED','COD_NOT_READY'
                       )),
    courier_remark_enc bytea,                        -- encrypted (remarks often contain phones/gate notes)
    preferred_language text CHECK (preferred_language IN ('en','hi','hinglish','ta')),
    attempted_at       timestamptz NOT NULL,
    ingested_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_ndr_event UNIQUE (tenant_scope, ndr_id, attempt_no),
    FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb)
);

CREATE INDEX idx_ndr_events_awb_attempt ON ndr_events (tenant_scope, awb, attempt_no DESC);
```

### 1.4 `conversations` (Aggregate Root + Fencing-Token Turn Lease)
```sql
CREATE TABLE conversations (
    conversation_id       text PRIMARY KEY,
    tenant_scope          text NOT NULL,
    awb                   text NOT NULL,
    is_eval               boolean NOT NULL DEFAULT false,
    reason_code           text NOT NULL CHECK (reason_code IN (
                              'CUSTOMER_NOT_REACHABLE','ADDRESS_ISSUE',
                              'FUTURE_DELIVERY_REQUESTED','CUSTOMER_REFUSED','COD_NOT_READY'
                          )),
    tms_api_key_hash      text NOT NULL,             -- sha256(key) for per-key 30 rpm limiter
    tms_api_key_enc       bytea NOT NULL,            -- encrypted key bound to conversation (never logged)
    session_token_hash    text,                      -- sha256(session_token) for /api/chat/* auth
    state                 text NOT NULL CHECK (state IN (
                              'NEW','OPEN','AWAITING_CONFIRMATION','PENDING_WRITE',
                              'RESOLVED','RTO_CONFIRMED','CLOSED_ABUSE','OPTED_OUT',
                              'ESCALATED_TO_OPS'
                          )),
    language              text NOT NULL CHECK (language IN ('en','hi','hinglish','ta')),
    takeover_active       boolean NOT NULL DEFAULT false,
    takeover_actor_label  text,                      -- optional ops label (not raw PII)
    confirmed_action_seq  integer NOT NULL DEFAULT 0 CHECK (confirmed_action_seq >= 0),
    pending_action_type   text CHECK (pending_action_type IN ('reattempt','address_update','prepaid','rto')),
    pending_action_enc    bytea,                     -- encrypted draft (address drafts contain PII)
    last_message_preview_safe text,                  -- safe template/redacted label only (zero free text)
    -- Short non-blocking turn lease (NEVER held across external HTTP calls)
    lease_owner           text,
    lease_until           timestamptz,
    fencing_token         bigint NOT NULL DEFAULT 0,
    -- Reminder scheduling (max 1 reminder ever sent)
    reminder_due_at       timestamptz,
    reminder_sent_at      timestamptz,
    reminder_skip_reason  text,
    created_at            timestamptz NOT NULL DEFAULT now(),
    resolved_at           timestamptz,
    updated_at            timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb)
);

-- At most ONE active conversation per (tenant_scope, awb)
CREATE UNIQUE INDEX uq_active_conv_per_shipment
    ON conversations (tenant_scope, awb)
    WHERE state IN ('NEW','OPEN','AWAITING_CONFIRMATION','PENDING_WRITE');

-- Ops console live queue filters
CREATE INDEX idx_conv_ops_queue
    ON conversations (is_eval, state, updated_at DESC);

-- Reminder worker due scan (live only; small partial index)
CREATE INDEX idx_conv_due_reminders
    ON conversations (reminder_due_at)
    WHERE is_eval = false
      AND reminder_due_at IS NOT NULL
      AND reminder_sent_at IS NULL
      AND state IN ('OPEN','AWAITING_CONFIRMATION');
```

### 1.5 `inbound_requests` (Claim Request ID *Before* Acting)
```sql
CREATE TABLE inbound_requests (
    conversation_id  text NOT NULL REFERENCES conversations (conversation_id),
    request_id       text NOT NULL,
    status           text NOT NULL CHECK (status IN ('PROCESSING','COMPLETED','FAILED')),
    response_json    jsonb,                          -- cached reply for exact idempotent replay
    claimed_at       timestamptz NOT NULL DEFAULT now(),
    completed_at     timestamptz,
    PRIMARY KEY (conversation_id, request_id)
);
```
> **Rule:** Execute `INSERT ... ON CONFLICT DO NOTHING` **before** running turn logic when `request_id` is supplied. Reap stale `PROCESSING` rows older than `60 seconds` (mark `FAILED` when no active lease holds the conversation, allowing safe client retry with the same `request_id`). When no `request_id` is supplied (e.g., eval graders), serialize turns using the `conversations` lease + `fencing_token` with a bounded `2-5s` wait before returning `409 conversation_busy`.

### 1.6 `messages`
```sql
CREATE TABLE messages (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id    text NOT NULL REFERENCES conversations (conversation_id),
    request_id         text,
    direction          text NOT NULL CHECK (direction IN ('inbound','outbound')),
    sender             text NOT NULL CHECK (sender IN ('customer','agent','ops')),
    template_id        text,                         -- required for automated outbound messages
    body_enc           bytea,                        -- encrypted full text (never logged)
    body_preview_safe  text,                         -- template summary or '[redacted customer message]' (no raw free text)
    created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_messages_conv_created ON messages (conversation_id, created_at, id);
```

### 1.7 `write_attempts` (Idempotent TMS Outbox + 1 Unresolved Write / Shipment)
```sql
CREATE TABLE write_attempts (
    write_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_scope     text NOT NULL,
    awb              text NOT NULL,
    conversation_id  text NOT NULL REFERENCES conversations (conversation_id),
    action_seq       integer NOT NULL CHECK (action_seq >= 1),
    action_type      text NOT NULL CHECK (action_type IN (
                         'reattempt','address_update','prepaid','rto','opt_out'
                     )),
    idempotency_key  text NOT NULL UNIQUE,           -- sha256(conv_id:action_seq:action_type:canonical_payload)
    payload_enc      bytea NOT NULL,                 -- encrypted payload (address updates contain PII)
    status           text NOT NULL CHECK (status IN (
                         'PENDING_WRITE','RECONCILING','SUCCEEDED','FAILED'
                     )),
    attempt_count    integer NOT NULL DEFAULT 0,
    last_http_status integer,
    last_error_code  text,
    fencing_token    bigint NOT NULL DEFAULT 0,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb),
    CONSTRAINT uq_conv_action_seq UNIQUE (conversation_id, action_seq)
);

-- At most ONE unresolved fulfillment write per shipment (blocks double-reschedule races).
-- Excludes 'opt_out' so a timed-out delivery write NEVER blocks syncing STOP suppression to TMS!
CREATE UNIQUE INDEX uq_one_unresolved_write_per_shipment
    ON write_attempts (tenant_scope, awb)
    WHERE status IN ('PENDING_WRITE','RECONCILING')
      AND action_type <> 'opt_out';

-- Reconciliation sweep index
CREATE INDEX idx_write_attempts_unresolved
    ON write_attempts (updated_at)
    WHERE status IN ('PENDING_WRITE','RECONCILING');
```
> **Stuck-Write Terminal Exit:** The reconciler transitions `PENDING_WRITE` / `RECONCILING` rows that exceed `max_reconcile_attempts` (default `5`) or `max_unresolved_age` (default `24 hours`) to `FAILED` (`last_error_code = 'reconcile_exhausted'`), sets `conversations.state = 'ESCALATED_TO_OPS'`, and appends a `timeline_events` row so a shipment is never frozen forever.

### 1.8 `opt_out_records` (Global Live Suppression vs. Namespaced Eval)
```sql
CREATE TABLE opt_out_records (
    scope               text NOT NULL,               -- 'live' (global across API keys!) or 'eval:<run_key_hash>'
    phone_hash          text NOT NULL,               -- HMAC-SHA256(pepper, normalized_10_digit)
    status              text NOT NULL CHECK (status IN ('CONFIRM_PENDING','OPTED_OUT')),
    confirmation_sent   boolean NOT NULL DEFAULT false,
    source_tenant_scope text,
    source_awb          text,
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, phone_hash)
);
```
> **Compensates for Live TMS Finding:** Because the TMS tracks `opted_out` per-AWB (proven in [INTEGRATION.md](INTEGRATION.md)), `scope = 'live'` enforces suppression across **all** AWBs and rotated API keys for that phone number. `CONFIRM_PENDING` is used **only** if the client explicitly approves a single opt-out confirmation. Presence of no row means active/not opted out (unused `ACTIVE` status removed).

### 1.9 `timeline_events` (Append-Only Audit Trail)
```sql
CREATE TABLE timeline_events (
    event_id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_scope       text NOT NULL,
    awb                text NOT NULL,
    conversation_id    text REFERENCES conversations (conversation_id),
    event_type         text NOT NULL,
    actor              text NOT NULL CHECK (actor IN ('system','agent','customer','ops','tms')),
    metadata_redacted  jsonb NOT NULL DEFAULT '{}'::jsonb, -- ZERO raw PII or API keys
    occurred_at        timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb)
);

CREATE INDEX idx_timeline_awb_time ON timeline_events (tenant_scope, awb, occurred_at, event_id);
CREATE INDEX idx_timeline_conv_time ON timeline_events (conversation_id, occurred_at, event_id)
    WHERE conversation_id IS NOT NULL;

-- Works even on managed free-tier Postgres owner roles where CREATE ROLE is restricted
CREATE FUNCTION prevent_timeline_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'timeline_events is append-only';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_timeline_events_immutable
    BEFORE UPDATE OR DELETE ON timeline_events
    FOR EACH ROW EXECUTE FUNCTION prevent_timeline_mutation();
```
> **Immutability (Defense in Depth):** Enforce the `BEFORE UPDATE OR DELETE` trigger **plus** grant `INSERT, SELECT` only on `timeline_events` to the runtime app DB role wherever the host permits `CREATE ROLE`.

### 1.10 `polling_state`, `ndr_poll_dead_letter`, `rate_limit_buckets` & `cost_records`
```sql
CREATE TABLE polling_state (
    tms_api_key_hash   text PRIMARY KEY,
    tenant_scope       text NOT NULL,
    next_page          integer NOT NULL DEFAULT 1 CHECK (next_page >= 1),
    retry_after_until  timestamptz,                  -- persists 429 Retry-After cooldown across ticks
    last_polled_at     timestamptz,
    last_error         text
);

-- Quarantine malformed TMS rows so 1 bad record never crashes a 50-row page
CREATE TABLE ndr_poll_dead_letter (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_scope       text NOT NULL,
    page_number        integer NOT NULL,
    error_reason       text NOT NULL,                -- schema field error code only (zero raw PII)
    raw_payload_enc    bytea NOT NULL,               -- encrypted for redacted debug review
    received_at        timestamptz NOT NULL DEFAULT now()
);

-- Optional shared minute-bucket limiter (use if running >1 worker without Redis)
CREATE TABLE rate_limit_buckets (
    tms_api_key_hash   text NOT NULL,
    bucket_minute      timestamptz NOT NULL,         -- date_trunc('minute', now())
    lane               text NOT NULL CHECK (lane IN ('poll','write','read')),
    request_count      integer NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    PRIMARY KEY (tms_api_key_hash, bucket_minute, lane)
);

CREATE TABLE cost_records (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversation_id   text REFERENCES conversations (conversation_id), -- NULL allowed for shared infra/poll cost
    idempotency_ref   text UNIQUE,                   -- prevents double-counting spend on retried turns
    category          text NOT NULL CHECK (category IN ('llm_tokens','template_msg','infra_estimate')),
    units             integer NOT NULL DEFAULT 0 CHECK (units >= 0),
    cost_inr          numeric(10,4) NOT NULL CHECK (cost_inr >= 0),
    model_or_channel  text,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX idx_cost_conv ON cost_records (conversation_id) WHERE conversation_id IS NOT NULL;
```
> **Polling Wrap Rule:** When TMS returns `next_page: null`, reset `polling_state.next_page = 1` on commit so subsequent ticks catch newly opened NDRs. Deduplicate by `(tenant_scope, ndr_id, attempt_no)` and ignore stale lower `attempt_no` rows.

---

## 2. Critical Atomic Query Patterns

### 2.1 Claim Turn Lease & Pre-Write Fencing Check (No Lock Held Across HTTP)
```sql
-- 1) Acquire short lease (no lock held across HTTP)
UPDATE conversations
   SET lease_owner   = $worker_id,
       lease_until   = now() + interval '30 seconds',
       fencing_token = fencing_token + 1,
       updated_at    = now()
 WHERE conversation_id = $conv_id
   AND (lease_until IS NULL OR lease_until < now())
RETURNING fencing_token, state, takeover_active, confirmed_action_seq;

-- 2) Pre-write tx: verify fencing_token BEFORE incrementing confirmed_action_seq & inserting PENDING_WRITE
UPDATE conversations
   SET confirmed_action_seq = confirmed_action_seq + 1,
       state                = 'PENDING_WRITE',
       lease_until          = now() + interval '30 seconds',
       updated_at           = now()
 WHERE conversation_id = $conv_id
   AND fencing_token   = $claimed_token
   AND takeover_active = false
RETURNING confirmed_action_seq;
```
- **Both** the pre-write `PENDING_WRITE` transaction **and** the final post-write commit check `WHERE conversation_id = $conv_id AND fencing_token = $claimed_token`. Cap per-turn HTTP budget below `25 seconds` (or renew lease before sleeping on `Retry-After`) so Worker B can never steal a live write.

### 2.2 Claim Due Reminder (Live Only, Lease-Safe, IST Quiet Hours, No Double Prefix)
```sql
WITH due AS (
    SELECT c.conversation_id
      FROM conversations c
      JOIN shipments s
        ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
     WHERE c.is_eval = false
       AND c.reminder_due_at <= now()
       AND c.reminder_due_at >= now() - interval '24 hours'  -- staleness cutoff
       AND c.reminder_sent_at IS NULL
       AND c.state IN ('OPEN','AWAITING_CONFIRMATION')
       AND (c.lease_until IS NULL OR c.lease_until < now())  -- never race active turn
       AND EXTRACT(HOUR FROM (now() AT TIME ZONE 'Asia/Kolkata')) BETWEEN 9 AND 20 -- 09:00-20:59 IST quiet hours
     ORDER BY c.reminder_due_at
     LIMIT 20
     FOR UPDATE OF c SKIP LOCKED
)
UPDATE conversations c
   SET reminder_sent_at     = CASE
                                WHEN c.takeover_active OR EXISTS (
                                    SELECT 1 FROM shipments s
                                    WHERE s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                                      AND (
                                          s.tms_opted_out = true
                                          OR s.tms_status IN ('DELIVERED','RTO_CONFIRMED')
                                          OR EXISTS (
                                              SELECT 1 FROM opt_out_records o
                                              WHERE o.phone_hash = s.phone_hash
                                                -- c.tenant_scope already carries 'eval:<run_key_hash>' when is_eval=true
                                                AND o.scope = CASE WHEN c.is_eval THEN c.tenant_scope ELSE 'live' END
                                                AND o.status = 'OPTED_OUT'
                                          )
                                      )
                                ) THEN NULL
                                ELSE now()
                              END,
       reminder_skip_reason = CASE
                                WHEN c.takeover_active THEN 'takeover_active'
                                WHEN EXISTS (
                                    SELECT 1 FROM shipments s
                                    WHERE s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                                      AND s.tms_status IN ('DELIVERED','RTO_CONFIRMED')
                                ) THEN 'terminal_tms_status'
                                WHEN EXISTS (
                                    SELECT 1 FROM shipments s
                                    WHERE s.tenant_scope = c.tenant_scope AND s.awb = c.awb
                                      AND (
                                          s.tms_opted_out = true
                                          OR EXISTS (
                                              SELECT 1 FROM opt_out_records o
                                              WHERE o.phone_hash = s.phone_hash
                                                AND o.scope = CASE WHEN c.is_eval THEN c.tenant_scope ELSE 'live' END
                                                AND o.status = 'OPTED_OUT'
                                          )
                                      )
                                ) THEN 'opted_out'
                                ELSE NULL
                              END,
       reminder_due_at      = NULL,
       updated_at           = now()
  FROM due
 WHERE c.conversation_id = due.conversation_id
RETURNING c.conversation_id, c.reminder_skip_reason;
```
> Clearing `reminder_due_at = NULL` even on skip prevents infinite re-claim loops on cron ticks. *(Rows older than the 24h staleness cutoff escalate cleanly to ops instead of firing stale reminders. For an actual web-chat send, also insert the outbound `messages` row inside the **same** short transaction when `reminder_skip_reason IS NULL`.)*

### 2.3 Honest Unit Cost Query (G1 — Excludes Later RTOs, Filtered, Zero-Rescue Safe)
```sql
WITH latest_outcome AS (
    SELECT DISTINCT ON (wa.tenant_scope, wa.awb)
           wa.tenant_scope, wa.awb, wa.action_type
      FROM write_attempts wa
      JOIN conversations c ON c.conversation_id = wa.conversation_id
      JOIN shipments s ON s.tenant_scope = wa.tenant_scope AND s.awb = wa.awb
     WHERE wa.status = 'SUCCEEDED'
       AND wa.action_type <> 'opt_out'
       AND ($is_eval IS NULL OR c.is_eval = $is_eval)
       AND ($brand_id IS NULL OR s.brand_id = $brand_id)
       AND ($from_ts IS NULL OR wa.updated_at >= $from_ts)
       AND ($to_ts IS NULL OR wa.updated_at < $to_ts)
     ORDER BY wa.tenant_scope, wa.awb, wa.action_seq DESC
),
rescued AS (
    SELECT COUNT(*) AS rescued_count
      FROM latest_outcome
     WHERE action_type IN ('reattempt','address_update','prepaid') -- excludes shipments later marked RTO
),
spend AS (
    SELECT COALESCE(SUM(cr.cost_inr), 0) AS total_inr
      FROM cost_records cr
      LEFT JOIN conversations c ON c.conversation_id = cr.conversation_id
      LEFT JOIN shipments s ON s.tenant_scope = c.tenant_scope AND s.awb = c.awb
     WHERE ($is_eval IS NULL OR cr.conversation_id IS NULL OR c.is_eval = $is_eval)
       AND ($brand_id IS NULL OR cr.conversation_id IS NULL OR s.brand_id = $brand_id)
       AND ($from_ts IS NULL OR cr.created_at >= $from_ts)
       AND ($to_ts IS NULL OR cr.created_at < $to_ts)
)
SELECT spend.total_inr,
       rescued.rescued_count,
       CASE WHEN rescued.rescued_count = 0 THEN NULL
            ELSE ROUND(spend.total_inr / rescued.rescued_count, 4)
       END AS cost_per_rescued_inr
  FROM spend CROSS JOIN rescued;
```

---

## 3. Connection Pooling, Indexing, Migrations & Recovery (`DBRE`)
- **PgBouncer Transaction Mode (Neon `-pooler` / Supabase `6543`):**
  - Use **two** URLs: pooled URL for FastAPI runtime, **direct/unpooled** URL for Alembic migrations.
  - Pass `connect_args={"statement_cache_size": 0, "prepared_statement_cache_size": 0}` on `create_async_engine(...)` (plus `poolclass=NullPool` when externally pooled, or bounded `pool_size=3, max_overflow=2` per single worker) to prevent `DuplicatePreparedStatementError` and free-tier pool exhaustion.
  - Use short `READ COMMITTED` transactions, zero session-level `SET` / `pg_advisory_lock`.
- **Supabase RLS Guard (if using Supabase):** Enable RLS on every table or revoke `anon`/`authenticated` grants on the exposed `public` schema so tables cannot leak over PostgREST.
- **Key Rotation Note:** Store versioned ciphertext (`MultiFernet` with key-ID fallback) for `*_enc` columns and plan a dual-hash transition before rotating `PHONE_HASH_PEPPER` (blind pepper rotation breaks `opt_out_records` lookups).
- **Migrations (Expand-Contract):** Forward-only, versioned migration files (never edit an applied migration). Separate DDL from batched data backfills. Set `SET LOCAL lock_timeout = '1s'` and `SET LOCAL statement_timeout = '5s'` inside short DDL transactions; wrap `alembic upgrade head` in a deploy advisory/mutex lock; use `CREATE INDEX CONCURRENTLY` outside transactions on populated tables (drop any `INVALID` index before retrying).
- **Foreign-Key Index Audit:** Every active FK lookup path is indexed (`ndr_events`, `timeline_events`, `cost_records`, `write_attempts.conversation_id`). Add full non-partial indexes on `conversations(tenant_scope, awb)` and `write_attempts(tenant_scope, awb)` if historical closed-shipment queries show sequential scans in `EXPLAIN ANALYZE`.
- **Backups, RPO/RTO & Restore Verification:** Target pilot **RPO <= 5 min** / **RTO <= 30 min** using managed Postgres point-in-time recovery (PITR). Verify with at least **one tested restore drill** into a throwaway database before production rollout (an untested backup is not a backup). Define retention window for encrypted PII columns (`phone_enc`, `address_enc`, `customer_name_enc`) post-pilot while keeping redacted `timeline_events` and KPI aggregates.
- **Local Dev / Unit Tests:** Run Postgres 16 in Docker (`docker-compose.yml`) or use repository-layer test doubles; avoid dialect divergence on partial unique indexes and `SKIP LOCKED`.
- **Query Hygiene:** Never `SELECT *` on tables holding `bytea` encrypted blobs in list/filter views; project only needed columns (`phone_last4`, `reason_code`, `last_message_preview_safe`, `state`, timestamps).
