"""Initial PostgreSQL 16 schema (13 hardened tables + trigger).

Matches docs/DATABASE_SCHEMA.md after the 14 L6 hardening fixes:
- PgBouncer transaction-pooler safe (no session advisory locks)
- opt_out excluded from uq_one_unresolved_write_per_shipment
- timeline_events immutable via BEFORE UPDATE OR DELETE trigger
- ndr_poll_dead_letter quarantines malformed TMS rows
- rate_limit_buckets supports multi-worker limiter if ever scaled past --workers 1
- cost_records supports NULL conversation_id + idempotency_ref UNIQUE

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-27
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_STATEMENTS: tuple[str, ...] = (
    "SET LOCAL lock_timeout = '1s'",
    "SET LOCAL statement_timeout = '15s'",
    # 1. brand_configs (G2 - subordinate to safety invariants)
    """
    CREATE TABLE brand_configs (
        brand_id         text PRIMARY KEY,
        display_name     text NOT NULL,
        tone             text NOT NULL DEFAULT 'warm_concise',
        allowed_actions  jsonb NOT NULL
                         DEFAULT '["reattempt","address_update","prepaid","rto"]'::jsonb,
        languages        jsonb NOT NULL DEFAULT '["en","hi","hinglish","ta"]'::jsonb,
        reminder_hours   integer NOT NULL DEFAULT 2 CHECK (reminder_hours BETWEEN 1 AND 24),
        updated_at       timestamptz NOT NULL DEFAULT now()
    )
    """,
    # 2. shipments (synced projection from TMS)
    """
    CREATE TABLE shipments (
        tenant_scope         text NOT NULL,
        awb                  text NOT NULL,
        brand_id             text NOT NULL DEFAULT 'default',
        tms_status           text NOT NULL,
        payment_mode         text NOT NULL,
        cod_amount_inr       numeric(10,2) NOT NULL CHECK (cod_amount_inr >= 0),
        city                 text NOT NULL,
        pincode              text NOT NULL CHECK (pincode ~ '^[0-9]{6}$'),
        latest_attempt_no    integer NOT NULL CHECK (latest_attempt_no >= 1),
        tms_opted_out        boolean NOT NULL DEFAULT false,
        address_enc          bytea,
        customer_name_enc    bytea,
        phone_enc            bytea,
        phone_last4          text CHECK (phone_last4 ~ '^[0-9]{4}$'),
        phone_hash           text NOT NULL,
        payment_link_enc     bytea,
        payment_link_sent_at timestamptz,
        next_attempt_date    date,
        next_attempt_slot    text CHECK (next_attempt_slot IN ('morning','afternoon','evening')),
        synced_at            timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (tenant_scope, awb)
    )
    """,
    "CREATE INDEX idx_shipments_phone_hash ON shipments (phone_hash)",
    "CREATE INDEX idx_shipments_brand_status ON shipments (brand_id, tms_status)",
    # 3. ndr_events (deduplicated polled/webhook NDR log)
    """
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
        courier_remark_enc bytea,
        preferred_language text CHECK (preferred_language IN ('en','hi','hinglish','ta')),
        attempted_at       timestamptz NOT NULL,
        ingested_at        timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uq_ndr_event UNIQUE (tenant_scope, ndr_id, attempt_no),
        FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb)
    )
    """,
    "CREATE INDEX idx_ndr_events_awb_attempt ON ndr_events (tenant_scope, awb, attempt_no DESC)",
    # 4. conversations (aggregate root + fencing-token turn lease)
    """
    CREATE TABLE conversations (
        conversation_id           text PRIMARY KEY,
        tenant_scope              text NOT NULL,
        awb                       text NOT NULL,
        is_eval                   boolean NOT NULL DEFAULT false,
        reason_code               text NOT NULL CHECK (reason_code IN (
                                      'CUSTOMER_NOT_REACHABLE','ADDRESS_ISSUE',
                                      'FUTURE_DELIVERY_REQUESTED','CUSTOMER_REFUSED','COD_NOT_READY'
                                  )),
        tms_api_key_hash          text NOT NULL,
        tms_api_key_enc           bytea NOT NULL,
        session_token_hash        text,
        state                     text NOT NULL CHECK (state IN (
                                      'NEW','OPEN','AWAITING_CONFIRMATION','PENDING_WRITE',
                                      'RESOLVED','RTO_CONFIRMED','CLOSED_ABUSE','OPTED_OUT',
                                      'ESCALATED_TO_OPS'
                                  )),
        language                  text NOT NULL CHECK (language IN ('en','hi','hinglish','ta')),
        takeover_active           boolean NOT NULL DEFAULT false,
        takeover_actor_label      text,
        confirmed_action_seq      integer NOT NULL DEFAULT 0 CHECK (confirmed_action_seq >= 0),
        pending_action_type       text CHECK (pending_action_type IN (
                                      'reattempt','address_update','prepaid','rto'
                                  )),
        pending_action_enc        bytea,
        last_message_preview_safe text,
        lease_owner               text,
        lease_until               timestamptz,
        fencing_token             bigint NOT NULL DEFAULT 0,
        reminder_due_at           timestamptz,
        reminder_sent_at          timestamptz,
        reminder_skip_reason      text,
        created_at                timestamptz NOT NULL DEFAULT now(),
        resolved_at               timestamptz,
        updated_at                timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb)
    )
    """,
    """
    CREATE UNIQUE INDEX uq_active_conv_per_shipment
        ON conversations (tenant_scope, awb)
        WHERE state IN ('NEW','OPEN','AWAITING_CONFIRMATION','PENDING_WRITE')
    """,
    "CREATE INDEX idx_conv_ops_queue ON conversations (is_eval, state, updated_at DESC)",
    """
    CREATE INDEX idx_conv_due_reminders
        ON conversations (reminder_due_at)
        WHERE is_eval = false
          AND reminder_due_at IS NOT NULL
          AND reminder_sent_at IS NULL
          AND state IN ('OPEN','AWAITING_CONFIRMATION')
    """,
    # 5. inbound_requests (claim request ID BEFORE acting)
    """
    CREATE TABLE inbound_requests (
        conversation_id  text NOT NULL REFERENCES conversations (conversation_id),
        request_id       text NOT NULL,
        status           text NOT NULL CHECK (status IN ('PROCESSING','COMPLETED','FAILED')),
        response_json    jsonb,
        claimed_at       timestamptz NOT NULL DEFAULT now(),
        completed_at     timestamptz,
        PRIMARY KEY (conversation_id, request_id)
    )
    """,
    # 6. messages
    """
    CREATE TABLE messages (
        id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        conversation_id   text NOT NULL REFERENCES conversations (conversation_id),
        request_id        text,
        direction         text NOT NULL CHECK (direction IN ('inbound','outbound')),
        sender            text NOT NULL CHECK (sender IN ('customer','agent','ops')),
        template_id       text,
        body_enc          bytea,
        body_preview_safe text,
        created_at        timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX idx_messages_conv_created ON messages (conversation_id, created_at, id)",
    # 7. write_attempts (idempotent TMS outbox + 1 unresolved fulfillment write/shipment)
    """
    CREATE TABLE write_attempts (
        write_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_scope     text NOT NULL,
        awb              text NOT NULL,
        conversation_id  text NOT NULL REFERENCES conversations (conversation_id),
        action_seq       integer NOT NULL CHECK (action_seq >= 1),
        action_type      text NOT NULL CHECK (action_type IN (
                             'reattempt','address_update','prepaid','rto','opt_out'
                         )),
        idempotency_key  text NOT NULL UNIQUE,
        payload_enc      bytea NOT NULL,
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
    )
    """,
    """
    CREATE UNIQUE INDEX uq_one_unresolved_write_per_shipment
        ON write_attempts (tenant_scope, awb)
        WHERE status IN ('PENDING_WRITE','RECONCILING')
          AND action_type <> 'opt_out'
    """,
    """
    CREATE INDEX idx_write_attempts_unresolved
        ON write_attempts (updated_at)
        WHERE status IN ('PENDING_WRITE','RECONCILING')
    """,
    # 8. opt_out_records (global live suppression vs namespaced eval)
    """
    CREATE TABLE opt_out_records (
        scope               text NOT NULL,
        phone_hash          text NOT NULL,
        status              text NOT NULL CHECK (status IN ('CONFIRM_PENDING','OPTED_OUT')),
        confirmation_sent   boolean NOT NULL DEFAULT false,
        source_tenant_scope text,
        source_awb          text,
        updated_at          timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (scope, phone_hash)
    )
    """,
    # 9. timeline_events (append-only audit trail + trigger immutability)
    """
    CREATE TABLE timeline_events (
        event_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_scope      text NOT NULL,
        awb               text NOT NULL,
        conversation_id   text REFERENCES conversations (conversation_id),
        event_type        text NOT NULL,
        actor             text NOT NULL CHECK (actor IN ('system','agent','customer','ops','tms')),
        metadata_redacted jsonb NOT NULL DEFAULT '{}'::jsonb,
        occurred_at       timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY (tenant_scope, awb) REFERENCES shipments (tenant_scope, awb)
    )
    """,
    """
    CREATE INDEX idx_timeline_awb_time
        ON timeline_events (tenant_scope, awb, occurred_at, event_id)
    """,
    """
    CREATE INDEX idx_timeline_conv_time
        ON timeline_events (conversation_id, occurred_at, event_id)
        WHERE conversation_id IS NOT NULL
    """,
    """
    CREATE FUNCTION prevent_timeline_mutation() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'timeline_events is append-only';
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE TRIGGER trg_timeline_events_immutable
        BEFORE UPDATE OR DELETE ON timeline_events
        FOR EACH ROW EXECUTE FUNCTION prevent_timeline_mutation()
    """,
    # 10. polling_state
    """
    CREATE TABLE polling_state (
        tms_api_key_hash  text PRIMARY KEY,
        tenant_scope      text NOT NULL,
        next_page         integer NOT NULL DEFAULT 1 CHECK (next_page >= 1),
        retry_after_until timestamptz,
        last_polled_at    timestamptz,
        last_error        text
    )
    """,
    # 11. ndr_poll_dead_letter
    """
    CREATE TABLE ndr_poll_dead_letter (
        id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        tenant_scope    text NOT NULL,
        page_number     integer NOT NULL,
        error_reason    text NOT NULL,
        raw_payload_enc bytea NOT NULL,
        received_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    # 12. rate_limit_buckets (optional shared multi-worker limiter)
    """
    CREATE TABLE rate_limit_buckets (
        tms_api_key_hash text NOT NULL,
        bucket_minute    timestamptz NOT NULL,
        lane             text NOT NULL CHECK (lane IN ('poll','write','read')),
        request_count    integer NOT NULL DEFAULT 0 CHECK (request_count >= 0),
        PRIMARY KEY (tms_api_key_hash, bucket_minute, lane)
    )
    """,
    # 13. cost_records (G1 honest unit economics)
    """
    CREATE TABLE cost_records (
        id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        conversation_id  text REFERENCES conversations (conversation_id),
        idempotency_ref  text UNIQUE,
        category         text NOT NULL CHECK (category IN (
                             'llm_tokens','template_msg','infra_estimate'
                         )),
        units            integer NOT NULL DEFAULT 0 CHECK (units >= 0),
        cost_inr         numeric(10,4) NOT NULL CHECK (cost_inr >= 0),
        model_or_channel text,
        created_at       timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX idx_cost_conv
        ON cost_records (conversation_id)
        WHERE conversation_id IS NOT NULL
    """,
)

DOWNGRADE_STATEMENTS: tuple[str, ...] = (
    "DROP TABLE IF EXISTS cost_records",
    "DROP TABLE IF EXISTS rate_limit_buckets",
    "DROP TABLE IF EXISTS ndr_poll_dead_letter",
    "DROP TABLE IF EXISTS polling_state",
    "DROP TRIGGER IF EXISTS trg_timeline_events_immutable ON timeline_events",
    "DROP FUNCTION IF EXISTS prevent_timeline_mutation()",
    "DROP TABLE IF EXISTS timeline_events",
    "DROP TABLE IF EXISTS opt_out_records",
    "DROP TABLE IF EXISTS write_attempts",
    "DROP TABLE IF EXISTS messages",
    "DROP TABLE IF EXISTS inbound_requests",
    "DROP TABLE IF EXISTS conversations",
    "DROP TABLE IF EXISTS ndr_events",
    "DROP TABLE IF EXISTS shipments",
    "DROP TABLE IF EXISTS brand_configs",
)


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
