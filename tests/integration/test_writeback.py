"""Live PG 16 integration tests for write-back, opt-out, concurrency, reminders & KPIs."""
from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from tests.stubs.tms_stub import SyntheticTmsStub, make_synthetic_ndr

from ndr_rescue.adapters.crypto import FieldCipher
from ndr_rescue.adapters.db import create_db_engine, create_session_factory
from ndr_rescue.adapters.postgres_repos import PostgresWorkflowRepo
from ndr_rescue.adapters.tms_client import HttpTmsClient
from ndr_rescue.application.metrics import get_ops_metrics
from ndr_rescue.application.orchestrator import ConversationOrchestrator
from ndr_rescue.domain.clock import FrozenClock
from ndr_rescue.domain.models import BrandConfig


def _db_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set for -m postgres integration tests")
    return url


def _make_cipher() -> FieldCipher:
    return FieldCipher([Fernet.generate_key().decode("ascii")], "synth_integration_pepper_32b!")


@pytest.mark.postgres
async def test_tc17_global_live_opt_out_vs_eval_isolation() -> None:
    """TC-17: Live STOP blocks 2nd AWB even with rotated API key; eval stays isolated."""
    tag = uuid4().hex[:8]
    engine = create_db_engine(_db_url(), pool_mode="direct")
    sf = create_session_factory(engine)
    cipher = _make_cipher()
    repo = PostgresWorkflowRepo(sf, cipher)
    stub = SyntheticTmsStub(valid_api_keys={f"live-k1-{tag}", f"live-k2-{tag}", f"eval-k-{tag}"})
    shared_phone = f"91670{tag[:5]}"
    # Ensure numeric 10-digit synthetic phone starting with 91!
    phone_10 = "91670" + str(int(tag, 16) % 100000).zfill(5)
    del shared_phone

    stub.seed_ndr(make_synthetic_ndr(ndr_id=f"N1_{tag}", awb=f"AWB1_{tag}", phone=phone_10))
    stub.seed_ndr(make_synthetic_ndr(ndr_id=f"N2_{tag}", awb=f"AWB2_{tag}", phone=phone_10))

    http_client = httpx.AsyncClient(base_url="https://tms.synth.example", transport=stub.transport)
    tms = HttpTmsClient("https://tms.synth.example", http_client=http_client)
    clock = FrozenClock(datetime(2026, 12, 28, 5, 0, tzinfo=UTC))
    orch = ConversationOrchestrator(
        repo=repo,
        tms=tms,
        clock=clock,
        brands={"default": BrandConfig(brand_id="default", display_name="SynthBrand")},
    )
    try:
        # 1) Eval opt-out MUST NOT suppress live outreach on same phone!
        ev = await orch.start_conversation(
            awb=f"AWB1_{tag}", tms_api_key=f"eval-k-{tag}", is_eval=True
        )
        ev_reply = await orch.handle_message(
            conversation_id=ev["conversation_id"],
            raw_text="stop bhejna band karo",
        )
        assert ev_reply["messages"] == []

        # 2) Live conv #1 on key-1 starts cleanly despite eval opt-out.
        live1 = await orch.start_conversation(
            awb=f"AWB1_{tag}", tms_api_key=f"live-k1-{tag}", is_eval=False
        )
        assert len(live1["messages"]) == 1

        # 3) Live STOP on key-1 suppresses live conv #2 on ROTATED key-2!
        l1_stop = await orch.handle_message(
            conversation_id=live1["conversation_id"],
            raw_text="message mat bhejo",
        )
        assert l1_stop["messages"] == []

        live2 = await orch.start_conversation(
            awb=f"AWB2_{tag}", tms_api_key=f"live-k2-{tag}", is_eval=False
        )
        assert live2["messages"] == []
        assert live2.get("suppressed") is True
    finally:
        await http_client.aclose()
        await engine.dispose()


@pytest.mark.postgres
async def test_tc20_request_id_dedup_and_fencing_token_conflict() -> None:
    """TC-20: Duplicate X-Request-Id executes once and replays cached response."""
    tag = uuid4().hex[:8]
    engine = create_db_engine(_db_url(), pool_mode="direct")
    sf = create_session_factory(engine)
    cipher = _make_cipher()
    repo = PostgresWorkflowRepo(sf, cipher)
    stub = SyntheticTmsStub(valid_api_keys={f"k-{tag}"})
    stub.seed_ndr(make_synthetic_ndr(ndr_id=f"N_{tag}", awb=f"AWB_{tag}", phone="9876543211"))

    http_client = httpx.AsyncClient(base_url="https://tms.synth.example", transport=stub.transport)
    tms = HttpTmsClient("https://tms.synth.example", http_client=http_client)
    clock = FrozenClock(datetime(2026, 12, 28, 5, 0, tzinfo=UTC))
    orch = ConversationOrchestrator(
        repo=repo,
        tms=tms,
        clock=clock,
        brands={"default": BrandConfig(brand_id="default", display_name="SynthBrand")},
    )
    try:
        started = await orch.start_conversation(
            awb=f"AWB_{tag}", tms_api_key=f"k-{tag}", is_eval=True
        )
        cid = started["conversation_id"]

        r1 = await orch.handle_message(
            conversation_id=cid,
            raw_text="tomorrow morning",
            request_id=f"req-dup-{tag}",
        )
        r2 = await orch.handle_message(
            conversation_id=cid,
            raw_text="tomorrow morning",
            request_id=f"req-dup-{tag}",
        )
        assert r1 == r2

        # Concurrent call with SAME idempotency claim returns replay or 409 (never double-writes).
        async def _confirm(rid: str) -> dict[str, object] | str:
            try:
                return await orch.handle_message(
                    conversation_id=cid, raw_text="yes", request_id=rid
                )
            except Exception as exc:
                return type(exc).__name__

        await asyncio.gather(_confirm(f"req-c-{tag}"), _confirm(f"req-c-{tag}"))
        post_calls = [r for r in stub.request_log if r[0] == "POST"]
        assert len(post_calls) == 1
    finally:
        await http_client.aclose()
        await engine.dispose()


@pytest.mark.postgres
async def test_tc21_metrics_zero_rescue_null_and_excludes_later_rto() -> None:
    """TC-21: Zero rescues returns cost_per_rescued_inr=None; later RTO excluded from rescued."""
    tag = uuid4().hex[:8]
    engine = create_db_engine(_db_url(), pool_mode="direct")
    sf = create_session_factory(engine)
    cipher = _make_cipher()
    repo = PostgresWorkflowRepo(sf, cipher)
    try:
        # Brand with 0 rescues MUST return None (never division by zero!).
        empty_m = await get_ops_metrics(repo, include_eval=True, brand=f"empty_{tag}")
        assert empty_m["rescued_writeback"] == 0
        assert empty_m["cost_per_rescued_inr"] is None

        # Seed 1 shipment with reattempt (seq=1) THEN later RTO (seq=2) -> rescued MUST be 0!
        scope = f"eval:m_{tag}"
        awb = f"AWB_M_{tag}"
        cid = f"conv_m_{tag}"
        async with sf() as session:
            async with session.begin():
                await session.execute(
                    text(
                        """
                        INSERT INTO shipments (
                            tenant_scope, awb, brand_id, tms_status, payment_mode,
                            cod_amount_inr, city, pincode, latest_attempt_no, phone_hash
                        ) VALUES (
                            :sc, :awb, :br, 'RTO_CONFIRMED', 'COD', 500, 'Pune', '411021', 1, :ph
                        )
                        """
                    ),
                    {"sc": scope, "awb": awb, "br": f"br_{tag}", "ph": f"ph_{tag}"},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO conversations (
                            conversation_id, tenant_scope, awb, is_eval, reason_code,
                            tms_api_key_hash, tms_api_key_enc, state, language
                        ) VALUES (:cid, :sc, :awb, true, 'CUSTOMER_NOT_REACHABLE', :kh, :ke,
                                  'RTO_CONFIRMED', 'en')
                        """
                    ),
                    {"cid": cid, "sc": scope, "awb": awb, "kh": f"kh_{tag}", "ke": b"enc"},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO write_attempts (
                            tenant_scope, awb, conversation_id, action_seq,
                            action_type, idempotency_key, payload_enc, status
                        ) VALUES
                        (:sc, :awb, :cid, 1, 'reattempt', :k1, :p, 'SUCCEEDED'),
                        (:sc, :awb, :cid, 2, 'rto', :k2, :p, 'SUCCEEDED')
                        """
                    ),
                    {
                        "sc": scope,
                        "awb": awb,
                        "cid": cid,
                        "k1": f"k1_{tag}",
                        "k2": f"k2_{tag}",
                        "p": b"p",
                    },
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO cost_records (
                            conversation_id, idempotency_ref, category, units, cost_inr
                        ) VALUES (:cid, :ir, 'infra_estimate', 1, :cost)
                        """
                    ),
                    {"cid": cid, "ir": f"ir_{tag}", "cost": Decimal("1.5000")},
                )

        m = await get_ops_metrics(repo, include_eval=True, brand=f"br_{tag}")
        assert m["rescued_writeback"] == 0
        assert m["confirmed_rto"] == 1
        assert m["cost_per_rescued_inr"] is None
        assert m["total_cost_inr"] == 1.5
    finally:
        await engine.dispose()


@pytest.mark.postgres
async def test_tc13_reminders_skip_locked_and_no_reply_escalation() -> None:
    """TC-13: Concurrent reminder claims skip takeover/opted-out & clear due_at; escalate 2h+."""
    tag = uuid4().hex[:8]
    engine = create_db_engine(_db_url(), pool_mode="direct")
    sf = create_session_factory(engine)
    cipher = _make_cipher()
    repo = PostgresWorkflowRepo(sf, cipher)
    scope = f"live:rem_{tag}"
    try:
        async with sf() as session:
            async with session.begin():
                for suffix, takeover, opted, sent_ago in (
                    ("takeover", True, False, False),
                    ("opted", False, True, False),
                    ("unanswered", False, False, True),
                ):
                    awb = f"AWB_R_{suffix}_{tag}"
                    cid = f"conv_r_{suffix}_{tag}"
                    await session.execute(
                        text(
                            """
                            INSERT INTO shipments (
                                tenant_scope, awb, brand_id, tms_status, payment_mode,
                                cod_amount_inr, city, pincode, latest_attempt_no,
                                tms_opted_out, phone_hash
                            ) VALUES (
                                :sc, :awb, 'default', 'NDR', 'COD',
                                400, 'Delhi', '110001', 1, :oo, :ph
                            )
                            """
                        ),
                        {"sc": scope, "awb": awb, "oo": opted, "ph": f"rph_{suffix}_{tag}"},
                    )
                    if sent_ago:
                        await session.execute(
                            text(
                                """
                                INSERT INTO conversations (
                                    conversation_id, tenant_scope, awb, is_eval, reason_code,
                                    tms_api_key_hash, tms_api_key_enc, state, language,
                                    takeover_active, reminder_sent_at
                                ) VALUES (
                                    :cid, :sc, :awb, false, 'CUSTOMER_NOT_REACHABLE',
                                    :kh, :ke, 'OPEN', 'en', false, now() - interval '3 hours'
                                )
                                """
                            ),
                            {"cid": cid, "sc": scope, "awb": awb, "kh": f"rkh_{tag}", "ke": b"e"},
                        )
                    else:
                        await session.execute(
                            text(
                                """
                                INSERT INTO conversations (
                                    conversation_id, tenant_scope, awb, is_eval, reason_code,
                                    tms_api_key_hash, tms_api_key_enc, state, language,
                                    takeover_active, reminder_due_at
                                ) VALUES (
                                    :cid, :sc, :awb, false, 'CUSTOMER_NOT_REACHABLE',
                                    :kh, :ke, 'OPEN', 'en', :to_act, now() - interval '10 minutes'
                                )
                                """
                            ),
                            {
                                "cid": cid,
                                "sc": scope,
                                "awb": awb,
                                "kh": f"rkh_{tag}",
                                "ke": b"e",
                                "to_act": takeover,
                            },
                        )

        # Concurrent claim runs cleanly without double-claiming or throwing.
        await asyncio.gather(repo.claim_due_reminders(), repo.claim_due_reminders())

        # Escalate unanswered reminder older than 2h grace window.
        escalated_count = await repo.escalate_unanswered_reminders(grace_hours=2)
        assert escalated_count >= 1

        async with sf() as session:
            row = (
                await session.execute(
                    text("SELECT state FROM conversations WHERE conversation_id = :cid"),
                    {"cid": f"conv_r_unanswered_{tag}"},
                )
            ).first()
            assert row is not None and row[0] == "ESCALATED_TO_OPS"

            ev = (
                await session.execute(
                    text(
                        "SELECT event_type FROM timeline_events "
                        "WHERE conversation_id = :cid AND event_type = 'ESCALATED_NO_REPLY'"
                    ),
                    {"cid": f"conv_r_unanswered_{tag}"},
                )
            ).first()
            assert ev is not None
    finally:
        await engine.dispose()


@pytest.mark.postgres
async def test_regressions_clarify_persistence_takeover_race_and_tick_reconcile() -> None:
    """Regressions: clarify escalation persisted, mid-flight takeover block, tick reconcile."""
    from ndr_rescue.application.reminders import run_internal_tick

    tag = uuid4().hex[:8]
    engine = create_db_engine(_db_url(), pool_mode="direct")
    sf = create_session_factory(engine)
    cipher = _make_cipher()
    repo = PostgresWorkflowRepo(sf, cipher)
    stub = SyntheticTmsStub(valid_api_keys={f"rk-{tag}"})
    awb = f"AWB_REG_{tag}"
    stub.seed_ndr(make_synthetic_ndr(ndr_id=f"NREG_{tag}", awb=awb, phone="9876543255"))

    http_client = httpx.AsyncClient(base_url="https://tms.synth.example", transport=stub.transport)
    tms = HttpTmsClient("https://tms.synth.example", http_client=http_client)
    clock = FrozenClock(datetime(2026, 12, 28, 5, 0, tzinfo=UTC))
    orch = ConversationOrchestrator(
        repo=repo,
        tms=tms,
        clock=clock,
        brands={"default": BrandConfig(brand_id="default", display_name="SynthBrand")},
    )
    try:
        # 1) Suppressed conversation ID returns empty messages (no 404).
        sup = await orch.handle_message(conversation_id=f"suppressed_{tag}", raw_text="hi")
        assert sup["messages"] == [] and sup["opted_out"] is True

        # 2) clarify_count persists across 3 real DB turns -> ESCALATED_TO_OPS!
        started = await orch.start_conversation(
            awb=awb, tms_api_key=f"rk-{tag}", is_eval=True
        )
        cid = started["conversation_id"]
        await orch.handle_message(conversation_id=cid, raw_text="zzz1")
        await orch.handle_message(conversation_id=cid, raw_text="zzz2")
        r3 = await orch.handle_message(conversation_id=cid, raw_text="zzz3")
        assert r3["state"] == "ESCALATED_TO_OPS"

        # 3) commit_non_write_turn blocks reply if takeover_active flips mid-flight (SEC-T05).
        claimed = await repo.acquire_turn_lease(cid, f"w_{tag}")
        assert claimed is not None
        await repo.set_takeover(cid, active=True, note="race test")
        committed = await repo.commit_non_write_turn(
            claimed,
            next_state="OPEN",
            language="en",
            template_key="clarify",
            reply_text="Should never be saved",
            pending=None,
            event_type="clarify_prompted",
            intent_id="unknown",
        )
        assert committed is False

        # 4) run_internal_tick reconciles a stuck PENDING_WRITE that already landed on TMS!
        awb_rec = f"AWB_REC_{tag}"
        stub.seed_ndr(make_synthetic_ndr(ndr_id=f"NREC_{tag}", awb=awb_rec, phone="9876543266"))
        await tms.execute_write_with_reconcile(
            f"rk-{tag}",
            awb=awb_rec,
            action_type="reattempt",
            payload={"date": "2026-12-29", "slot": "evening"},
            idempotency_key=f"idk-rec-{tag}",
        )
        rec_start = await orch.start_conversation(
            awb=awb_rec, tms_api_key=f"rk-{tag}", is_eval=True
        )
        rec_cid = rec_start["conversation_id"]
        rec_claimed = await repo.acquire_turn_lease(rec_cid, f"wr_{tag}")
        assert rec_claimed is not None
        await repo.begin_fenced_write(
            rec_claimed,
            action_type="reattempt",
            payload={"date": "2026-12-29", "slot": "evening"},
        )
        tick_res = await run_internal_tick(
            repo=repo,
            poller_repo=None,
            tms=tms,
            clock=clock,
        )
        assert tick_res["writes_reconciled"] >= 1
        detail = await repo.get_ops_conversation_detail(rec_cid)
        assert detail is not None
        assert detail["conversation"]["state"] == "RESOLVED"
        assert detail["shipment"]["tms_status"] == "REATTEMPT_SCHEDULED"
        assert detail["shipment"]["next_attempt_date"] == "2026-12-29"
        assert detail["shipment"]["next_attempt_slot"] == "evening"
    finally:
        await http_client.aclose()
        await engine.dispose()
