"""End-to-end API tests against FastAPI + PG 16 + SyntheticTmsStub (TC-18, TC-21, TC-22)."""
from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from tests.stubs.tms_stub import SyntheticTmsStub, make_synthetic_ndr

from ndr_rescue.adapters.crypto import FieldCipher
from ndr_rescue.adapters.db import create_db_engine
from ndr_rescue.adapters.tms_client import HttpTmsClient
from ndr_rescue.config.settings import Settings
from ndr_rescue.domain.clock import FrozenClock
from ndr_rescue.main import create_app


def _db_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail("TEST_DATABASE_URL must be set for -m postgres E2E tests")
    return url


@pytest.mark.postgres
async def test_tc18_eval_disabled_404_and_auth_and_422_pii_stripper() -> None:
    """TC-18: EVAL_HOOKS_ENABLED=false returns 404; ops/tick return 401; 422 strips input."""
    engine = create_db_engine(_db_url(), pool_mode="direct")
    stub = SyntheticTmsStub()
    http_client = httpx.AsyncClient(base_url="https://tms.synth.example", transport=stub.transport)
    tms = HttpTmsClient("https://tms.synth.example", http_client=http_client)
    settings = Settings(
        app_env="test",
        eval_hooks_enabled=False,
        ops_admin_token="ops-secret-token-value-1234",
        internal_tick_secret="tick-secret-token-value-1234",
    )
    app = create_app(
        settings=settings,
        engine=engine,
        tms=tms,
        clock=FrozenClock(datetime(2026, 12, 28, 5, 0, tzinfo=UTC)),
        cipher=FieldCipher(
            [Fernet.generate_key().decode("ascii")],
            "e2e_test_pepper_32_bytes_long!",
        ),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            live = await client.get("/health/live")
            assert live.status_code == 200
            assert live.headers["x-content-type-options"] == "nosniff"
            assert live.headers["x-frame-options"] == "DENY"

            ready = await client.get("/health/ready")
            assert ready.status_code == 200

            ev = await client.post(
                "/api/eval/conversations",
                json={"awb": "AWB1", "tms_api_key": "synth-key-a"},
            )
            assert ev.status_code == 404

            ops = await client.get("/api/ops/conversations")
            assert ops.status_code == 401

            tick = await client.post("/internal/tick")
            assert tick.status_code == 401

            # 422 MUST strip raw 'input' so customer PII never echoes back!
            bad_422 = await client.post(
                "/api/ops/conversations/c1/messages",
                headers={"Authorization": "Bearer ops-secret-token-value-1234"},
                json={"text": ""},
            )
            assert bad_422.status_code == 422
            assert "input" not in str(bad_422.json()["details"])
            assert "request_id" in bad_422.json()

    await http_client.aclose()
    await engine.dispose()


@pytest.mark.postgres
async def test_tc22_tc21_eval_contract_writeback_and_ops_takeover() -> None:
    """TC-22 + TC-21: Immutable eval contract, immediate TMS write-back, and ops takeover."""
    tag = uuid4().hex[:8]
    engine = create_db_engine(_db_url(), pool_mode="direct")
    stub = SyntheticTmsStub(valid_api_keys={f"eval-k-{tag}", f"ops-k-{tag}"})
    awb = f"AWB_E2E_{tag}"
    stub.seed_ndr(make_synthetic_ndr(ndr_id=f"NE_{tag}", awb=awb, phone="9876543299"))
    stub_http = httpx.AsyncClient(base_url="https://tms.synth.example", transport=stub.transport)
    tms = HttpTmsClient("https://tms.synth.example", http_client=stub_http)

    ops_token = "ops-admin-e2e-token-123456"
    tick_token = "tick-admin-e2e-token-123456"
    settings = Settings(
        app_env="test",
        eval_hooks_enabled=True,
        ops_admin_token=ops_token,
        internal_tick_secret=tick_token,
    )
    app = create_app(
        settings=settings,
        engine=engine,
        tms=tms,
        clock=FrozenClock(datetime(2026, 12, 28, 5, 0, tzinfo=UTC)),  # Mon 10:30 IST
        cipher=FieldCipher(
            [Fernet.generate_key().decode("ascii")],
            "e2e_test_pepper_32_bytes_long!",
        ),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1) Start eval conversation + idempotent repeat returns same conversation_id
            r_start = await client.post(
                "/api/eval/conversations",
                json={"awb": awb, "tms_api_key": f"eval-k-{tag}"},
            )
            assert r_start.status_code == 200
            start_body = r_start.json()
            assert set(start_body.keys()) == {"conversation_id", "messages"}
            cid = start_body["conversation_id"]

            r_dup = await client.post(
                "/api/eval/conversations",
                json={"awb": awb, "tms_api_key": f"eval-k-{tag}"},
            )
            assert r_dup.json()["conversation_id"] == cid

            # 2) Send re-attempt request -> asks confirmation (0 writes yet!)
            r_msg1 = await client.post(
                f"/api/eval/conversations/{cid}/messages",
                json={"text": "deliver tomorrow morning"},
            )
            assert r_msg1.status_code == 200
            assert set(r_msg1.json().keys()) == {"messages"}
            assert stub.shipments[awb].status == "NDR"

            # 3) Confirm "Yes" -> returns AFTER synchronous TMS write-back!
            r_msg2 = await client.post(
                f"/api/eval/conversations/{cid}/messages",
                json={"text": "Yes"},
            )
            assert r_msg2.status_code == 200
            assert stub.shipments[awb].status == "REATTEMPT_SCHEDULED"
            assert stub.shipments[awb].next_attempt == {"date": "2026-12-29", "slot": "morning"}

            # 4) Ops console checks (masked phone, takeover guard, manual send 409 -> 201)
            ops_hdr = {"Authorization": f"Bearer {ops_token}"}
            listing = await client.get(
                "/api/ops/conversations?include_eval=true&limit=100",
                headers=ops_hdr,
            )
            assert listing.status_code == 200
            row = next(x for x in listing.json()["data"] if x["conversation_id"] == cid)
            assert row["masked_phone"] == "XXXXXX3299"
            assert "9876543299" not in str(row)

            # Confirm shipments projection updated synchronously on reattempt!
            detail_res = await client.get(f"/api/ops/conversations/{cid}", headers=ops_hdr)
            assert detail_res.status_code == 200
            assert detail_res.json()["shipment"]["tms_status"] == "REATTEMPT_SCHEDULED"
            assert detail_res.json()["shipment"]["next_attempt_date"] == "2026-12-29"
            assert detail_res.json()["shipment"]["next_attempt_slot"] == "morning"

            # Manual send BEFORE takeover -> 409 takeover_required
            pre_send = await client.post(
                f"/api/ops/conversations/{cid}/messages",
                headers=ops_hdr,
                json={"text": "Calling you shortly."},
            )
            assert pre_send.status_code == 409
            assert pre_send.json()["code"] == "takeover_required"

            # Enable takeover -> manual send succeeds 201
            tk = await client.post(
                f"/api/ops/conversations/{cid}/takeover",
                headers=ops_hdr,
                json={"active": True, "note": "desk"},
            )
            assert tk.status_code == 200
            post_send = await client.post(
                f"/api/ops/conversations/{cid}/messages",
                headers=ops_hdr,
                json={"text": "Calling you shortly."},
            )
            assert post_send.status_code == 201

            # Protected /internal/tick succeeds with Bearer token
            tick = await client.post(
                "/internal/tick",
                headers={"Authorization": f"Bearer {tick_token}"},
            )
            assert tick.status_code == 200
            assert "reminders_sent" in tick.json()

            # G2 brands + G1 eval-summary endpoints (protected by ops Bearer token)
            brands_unauth = await client.get("/api/ops/brands")
            assert brands_unauth.status_code == 401
            brands_res = await client.get("/api/ops/brands", headers=ops_hdr)
            assert brands_res.status_code == 200
            assert len(brands_res.json()["brands"]) >= 1
            assert len(brands_res.json()["locked_safety_invariants"]) >= 5

            eval_sum = await client.get("/api/ops/eval-summary", headers=ops_hdr)
            assert eval_sum.status_code == 200
            assert "available" in eval_sum.json()

            # SEC-T05: after takeover_active=true, bot reply and bot write are BLOCKED!
            post_count_before = len([r for r in stub.request_log if r[0] == "POST"])
            bot_blocked = await client.post(
                f"/api/eval/conversations/{cid}/messages",
                json={"text": "deliver 2026-12-30 afternoon"},
            )
            assert bot_blocked.status_code == 200
            assert bot_blocked.json()["messages"] == []
            post_count_after = len([r for r in stub.request_log if r[0] == "POST"])
            assert post_count_after == post_count_before

            # SEC-T03: manual ops send after STOP MUST return 409 customer_opted_out!
            awb2 = f"AWB_OO_{tag}"
            stub.seed_ndr(make_synthetic_ndr(ndr_id=f"NOO_{tag}", awb=awb2, phone="9876543288"))
            oo_start = await client.post(
                "/api/eval/conversations",
                json={"awb": awb2, "tms_api_key": f"eval-k-{tag}"},
            )
            oo_cid = oo_start.json()["conversation_id"]
            stop_turn = await client.post(
                f"/api/eval/conversations/{oo_cid}/messages",
                json={"text": "idiot scammer stop bhejna band karo"},  # SEC-T06!
            )
            assert stop_turn.status_code == 200
            assert stop_turn.json()["messages"] == []
            blocked_ops = await client.post(
                f"/api/ops/conversations/{oo_cid}/messages",
                headers=ops_hdr,
                json={"text": "Trying to message opted out user"},
            )
            assert blocked_ops.status_code == 409
            assert blocked_ops.json()["code"] == "customer_opted_out"

            # CSP header present on API responses
            assert "content-security-policy" in r_start.headers

            # Keyset cursor pagination on /api/ops/conversations works cleanly
            p1 = await client.get(
                "/api/ops/conversations?include_eval=true&limit=1",
                headers=ops_hdr,
            )
            assert p1.status_code == 200
            cur = p1.json()["next_cursor"]
            assert cur is not None
            p2 = await client.get(
                f"/api/ops/conversations?include_eval=true&limit=1&cursor={cur}",
                headers=ops_hdr,
            )
            assert p2.status_code == 200
            assert (
                p2.json()["data"][0]["conversation_id"]
                != p1.json()["data"][0]["conversation_id"]
            )

            # /api/chat/* lifecycle: start, history, send, auth 401, takeover != STOP!
            awb3 = f"AWB_CHAT_{tag}"
            stub.seed_ndr(make_synthetic_ndr(ndr_id=f"NCH_{tag}", awb=awb3, phone="9876543277"))
            chat_start = await client.post(
                "/api/chat/sessions",
                json={"awb": awb3, "tms_api_key": f"ops-k-{tag}"},
            )
            assert chat_start.status_code == 200
            c_id = chat_start.json()["conversation_id"]
            c_tok = chat_start.json()["session_token"]
            chat_hdr = {"Authorization": f"Bearer {c_tok}"}

            bad_hist = await client.get(
                f"/api/chat/sessions/{c_id}/messages",
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert bad_hist.status_code == 401

            hist = await client.get(f"/api/chat/sessions/{c_id}/messages", headers=chat_hdr)
            assert hist.status_code == 200
            assert len(hist.json()["messages"]) == 1

            # Takeover returns takeover_active=true & opted_out=false (no false STOP lockout!).
            await client.post(
                f"/api/ops/conversations/{c_id}/takeover",
                headers=ops_hdr,
                json={"active": True, "note": "human joined"},
            )
            paused_reply = await client.post(
                f"/api/chat/sessions/{c_id}/messages",
                headers=chat_hdr,
                json={"text": "tomorrow morning"},
            )
            assert paused_reply.status_code == 200
            assert paused_reply.json()["messages"] == []
            assert paused_reply.json()["takeover_active"] is True
            assert paused_reply.json()["opted_out"] is False

    await stub_http.aclose()
    await engine.dispose()
