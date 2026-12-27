"""Migration DDL integrity tests (offline) + live PG 16 test (when TEST_DATABASE_URL set)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from ndr_rescue.adapters.db import create_db_engine, normalize_asyncpg_url

REPO_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_TABLES: tuple[str, ...] = (
    "brand_configs",
    "shipments",
    "ndr_events",
    "conversations",
    "inbound_requests",
    "messages",
    "write_attempts",
    "opt_out_records",
    "timeline_events",
    "polling_state",
    "ndr_poll_dead_letter",
    "rate_limit_buckets",
    "cost_records",
)


def test_normalize_asyncpg_url_variants() -> None:
    assert normalize_asyncpg_url("postgres://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    assert normalize_asyncpg_url("postgresql://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    assert (
        normalize_asyncpg_url("postgresql+asyncpg://u:p@h/db")
        == "postgresql+asyncpg://u:p@h/db"
    )


def test_alembic_0001_offline_sql_contains_all_hardened_invariants() -> None:
    """Compile migration 0001 to SQL without requiring a running DB daemon."""
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"alembic --sql failed:\n{result.stderr}"
    sql = result.stdout

    for table in EXPECTED_TABLES:
        assert f"CREATE TABLE {table}" in sql, f"Missing table: {table}"

    assert "uq_active_conv_per_shipment" in sql
    assert "uq_one_unresolved_write_per_shipment" in sql
    assert "action_type <> 'opt_out'" in sql
    assert "trg_timeline_events_immutable" in sql
    assert "BEFORE UPDATE OR DELETE ON timeline_events" in sql
    assert "retry_after_until" in sql
    assert "idempotency_ref" in sql
    assert "phone_last4" in sql
    assert "body_preview_safe" in sql
    assert "pending_action_enc" in sql
    assert "courier_remark_enc" in sql
    assert "idx_conv_due_reminders" in sql
    assert "is_eval = false" in sql


@pytest.mark.postgres
async def test_live_pg16_hardened_invariants() -> None:
    """Live PostgreSQL 16 verification of all 13 tables, trigger, and partial unique indexes."""
    db_url = os.environ.get("TEST_DATABASE_URL")
    if not db_url:
        pytest.fail("TEST_DATABASE_URL must be set when running -m postgres tests")

    engine = create_db_engine(db_url, pool_mode="direct")
    tag = uuid4().hex[:10]
    scope = f"eval:test_{tag}"
    awb = f"AWB_{tag}"
    conv_id = f"conv_{tag}"
    conv_id_2 = f"conv2_{tag}"

    try:
        async with engine.connect() as conn:
            # Start explicit transaction before first query (SQLAlchemy 2.x autobegin)
            trans = await conn.begin()
            try:
                # 1) All 13 tables exist
                res = await conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public'"
                    )
                )
                found = {row[0] for row in res.fetchall()}
                missing = set(EXPECTED_TABLES) - found
                assert not missing, f"Missing tables in live PG 16: {sorted(missing)}"

                # 2) Seed synthetic shipment + active conversation inside outer txn
                await conn.execute(
                    text(
                        """
                        INSERT INTO shipments (
                            tenant_scope, awb, brand_id, tms_status, payment_mode,
                            cod_amount_inr, city, pincode, latest_attempt_no,
                            phone_last4, phone_hash
                        ) VALUES (
                            :scope, :awb, 'default', 'NDR', 'COD',
                            499.00, 'Bengaluru', '560038', 1,
                            '3210', :phash
                        )
                        """
                    ),
                    {"scope": scope, "awb": awb, "phash": f"hash_{tag}"},
                )
                await conn.execute(
                    text(
                        """
                        INSERT INTO conversations (
                            conversation_id, tenant_scope, awb, is_eval, reason_code,
                            tms_api_key_hash, tms_api_key_enc, state, language
                        ) VALUES (
                            :cid, :scope, :awb, true, 'CUSTOMER_NOT_REACHABLE',
                            :khash, :kenc, 'OPEN', 'en'
                        )
                        """
                    ),
                    {
                        "cid": conv_id,
                        "scope": scope,
                        "awb": awb,
                        "khash": f"k_{tag}",
                        "kenc": b"enc_key",
                    },
                )

                # 3) Partial unique index blocks 2nd active conversation on same shipment
                sp_conv = await conn.begin_nested()
                with pytest.raises(IntegrityError):
                    await conn.execute(
                        text(
                            """
                            INSERT INTO conversations (
                                conversation_id, tenant_scope, awb, is_eval, reason_code,
                                tms_api_key_hash, tms_api_key_enc, state, language
                            ) VALUES (
                                :cid, :scope, :awb, true, 'CUSTOMER_NOT_REACHABLE',
                                :khash, :kenc, 'OPEN', 'en'
                            )
                            """
                        ),
                        {
                            "cid": conv_id_2,
                            "scope": scope,
                            "awb": awb,
                            "khash": f"k_{tag}",
                            "kenc": b"enc_key",
                        },
                    )
                await sp_conv.rollback()

                # 4) Insert 1 unresolved fulfillment write
                await conn.execute(
                    text(
                        """
                        INSERT INTO write_attempts (
                            tenant_scope, awb, conversation_id, action_seq,
                            action_type, idempotency_key, payload_enc, status
                        ) VALUES (
                            :scope, :awb, :cid, 1,
                            'reattempt', :ikey, :penc, 'PENDING_WRITE'
                        )
                        """
                    ),
                    {
                        "scope": scope,
                        "awb": awb,
                        "cid": conv_id,
                        "ikey": f"ik1_{tag}",
                        "penc": b"p",
                    },
                )

                # 4b) 2nd unresolved fulfillment write MUST be blocked
                sp_write = await conn.begin_nested()
                with pytest.raises(IntegrityError):
                    await conn.execute(
                        text(
                            """
                            INSERT INTO write_attempts (
                                tenant_scope, awb, conversation_id, action_seq,
                                action_type, idempotency_key, payload_enc, status
                            ) VALUES (
                                :scope, :awb, :cid, 2,
                                'address_update', :ikey, :penc, 'RECONCILING'
                            )
                            """
                        ),
                        {
                            "scope": scope,
                            "awb": awb,
                            "cid": conv_id,
                            "ikey": f"ik2_{tag}",
                            "penc": b"p",
                        },
                    )
                await sp_write.rollback()

                # 4c) Concurrent opt_out write MUST SUCCEED (non-blocking lane!)
                await conn.execute(
                    text(
                        """
                        INSERT INTO write_attempts (
                            tenant_scope, awb, conversation_id, action_seq,
                            action_type, idempotency_key, payload_enc, status
                        ) VALUES (
                            :scope, :awb, :cid, 2,
                            'opt_out', :ikey, :penc, 'PENDING_WRITE'
                        )
                        """
                    ),
                    {
                        "scope": scope,
                        "awb": awb,
                        "cid": conv_id,
                        "ikey": f"ik3_{tag}",
                        "penc": b"p",
                    },
                )

                # 5) timeline_events append-only trigger blocks UPDATE and DELETE (TC-19)
                await conn.execute(
                    text(
                        """
                        INSERT INTO timeline_events (
                            tenant_scope, awb, conversation_id, event_type, actor, metadata_redacted
                        ) VALUES (
                            :scope, :awb, :cid, 'WRITE_QUEUED', 'agent', '{}'::jsonb
                        )
                        """
                    ),
                    {"scope": scope, "awb": awb, "cid": conv_id},
                )
                sp_upd = await conn.begin_nested()
                with pytest.raises(DBAPIError, match="append-only"):
                    await conn.execute(
                        text(
                            "UPDATE timeline_events SET event_type = 'TAMPERED' "
                            "WHERE tenant_scope = :scope"
                        ),
                        {"scope": scope},
                    )
                await sp_upd.rollback()

                sp_del = await conn.begin_nested()
                with pytest.raises(DBAPIError, match="append-only"):
                    await conn.execute(
                        text("DELETE FROM timeline_events WHERE tenant_scope = :scope"),
                        {"scope": scope},
                    )
                await sp_del.rollback()

                # 6) cost_records allows NULL conversation_id and enforces idempotency_ref UNIQUE
                await conn.execute(
                    text(
                        """
                        INSERT INTO cost_records (
                            conversation_id, idempotency_ref, category, units, cost_inr
                        ) VALUES (
                            NULL, :iref, 'infra_estimate', 1, 0.0500
                        )
                        """
                    ),
                    {"iref": f"cost_{tag}"},
                )
                sp_cost = await conn.begin_nested()
                with pytest.raises(IntegrityError):
                    await conn.execute(
                        text(
                            """
                            INSERT INTO cost_records (
                                conversation_id, idempotency_ref, category, units, cost_inr
                            ) VALUES (
                                NULL, :iref, 'infra_estimate', 1, 0.0500
                            )
                            """
                        ),
                        {"iref": f"cost_{tag}"},
                    )
                await sp_cost.rollback()
            finally:
                await trans.rollback()
    finally:
        await engine.dispose()
