"""TMS client, rate limiter, poller, and stub self-tests (TC-01..TC-05, TMS-Q1..Q4)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from tests.conftest import FakeClock
from tests.stubs.tms_stub import FaultAction, SyntheticTmsStub, make_synthetic_ndr

from ndr_rescue.adapters.rate_limiter import (
    InMemoryKeyRateLimiter,
    hash_api_key,
    parse_retry_after,
)
from ndr_rescue.adapters.tms_client import HttpTmsClient, is_write_applied
from ndr_rescue.application.poller import poll_open_ndrs
from ndr_rescue.application.ports import (
    NdrEventDTO,
    PollingCursorDTO,
    RawNdrRecordError,
)
from ndr_rescue.domain.errors import (
    TmsAuthError,
    TmsOptedOutError,
    TmsOutcomeUncertainError,
    TmsRateLimitError,
    TmsTerminalError,
    TmsValidationError,
)

BASE_URL = "https://tms.synth.example"


class InMemoryPollerRepo:
    """In-memory PollerRepoPort fake enforcing dedup + monotonic attempt_no."""

    def __init__(self) -> None:
        self.cursors: dict[str, PollingCursorDTO] = {}
        self.seen_keys: set[tuple[str, str, int]] = set()
        self.latest_attempt: dict[tuple[str, str], int] = {}
        self.events: list[NdrEventDTO] = []
        self.dead_letters: list[RawNdrRecordError] = []

    async def get_cursor(self, api_key_hash: str, tenant_scope: str) -> PollingCursorDTO:
        return self.cursors.get(
            api_key_hash,
            PollingCursorDTO(
                tms_api_key_hash=api_key_hash,
                tenant_scope=tenant_scope,
                next_page=1,
                retry_after_until=None,
            ),
        )

    async def save_cursor(
        self,
        api_key_hash: str,
        tenant_scope: str,
        *,
        next_page: int,
        polled_at: datetime,
        retry_after_until: datetime | None = None,
        last_error: str | None = None,
    ) -> None:
        del polled_at, last_error
        self.cursors[api_key_hash] = PollingCursorDTO(
            tms_api_key_hash=api_key_hash,
            tenant_scope=tenant_scope,
            next_page=next_page,
            retry_after_until=retry_after_until,
        )

    async def upsert_ndr_event(self, tenant_scope: str, event: NdrEventDTO) -> bool:
        dedup_key = (tenant_scope, event.ndr_id, event.attempt_no)
        if dedup_key in self.seen_keys:
            return False
        awb_key = (tenant_scope, event.awb)
        prev_attempt = self.latest_attempt.get(awb_key, 0)
        if event.attempt_no < prev_attempt:
            return False
        self.seen_keys.add(dedup_key)
        self.latest_attempt[awb_key] = event.attempt_no
        self.events.append(event)
        return True

    async def quarantine_dead_letter(self, tenant_scope: str, error: RawNdrRecordError) -> None:
        del tenant_scope
        self.dead_letters.append(error)


def _make_client(
    stub: SyntheticTmsStub,
    *,
    rate_limiter: InMemoryKeyRateLimiter | None = None,
    clock: FakeClock | None = None,
    max_retries: int = 3,
) -> tuple[HttpTmsClient, list[float]]:
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        if clock is not None:
            clock.advance(delay)

    http_client = httpx.AsyncClient(base_url=BASE_URL, transport=stub.transport)
    client = HttpTmsClient(
        BASE_URL,
        rate_limiter=rate_limiter,
        http_client=http_client,
        max_retries=max_retries,
        base_backoff_seconds=0.1,
        max_backoff_seconds=0.5,
        sleep_fn=fake_sleep,
        mono_fn=clock.monotonic if clock else None,
        rng_fn=lambda lo, hi: (lo + hi) / 2.0,
    )
    return client, sleeps


async def test_tc01_poll_pagination_dedup_stale_and_dead_letter(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
) -> None:
    """TC-01: 3-page feed with dup, stale attempt_no=1 after 2, and malformed poison row."""
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1", attempt_no=2))
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1", attempt_no=2))  # dup
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1_STALE", awb="AWB1", attempt_no=1))  # stale
    # Malformed row missing required reason_code (must quarantine without failing page)
    bad = make_synthetic_ndr(ndr_id="BAD", awb="AWB_BAD")
    bad["reason_code"] = "UNKNOWN_BOGUS"
    tms_stub.ndrs.append(bad)
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N2", awb="AWB2", attempt_no=1))

    client, _ = _make_client(tms_stub, clock=fake_clock)
    repo = InMemoryPollerRepo()
    key_hash = hash_api_key("synth-key-a")

    summary = await poll_open_ndrs(
        tms=client,
        repo=repo,
        clock=fake_clock,
        api_key="synth-key-a",
        api_key_hash=key_hash,
        tenant_scope="live:synth",
        per_page=2,
        max_pages=10,
    )

    assert summary.pages_fetched == 3
    assert summary.events_inserted == 2
    assert summary.events_skipped == 2
    assert summary.dead_lettered == 1
    assert summary.next_page == 1  # wrapped back to 1 after next_page=None
    assert repo.latest_attempt[("live:synth", "AWB1")] == 2
    assert repo.dead_letters[0].error_reason == "invalid_reason_code"


async def test_tc02_per_key_rate_limit_and_retry_after_parsing(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
) -> None:
    """TC-02: Retry-After numeric + HTTP-date; K_a pause does not affect K_b; poll lane <=15."""
    now = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
    assert parse_retry_after("7", now_utc=now) == pytest.approx(7.0)
    http_date = format_datetime(now + timedelta(seconds=12), usegmt=True)
    assert parse_retry_after(http_date, now_utc=now) == pytest.approx(12.0, abs=1.0)
    assert parse_retry_after(None, now_utc=now) == pytest.approx(2.0)

    async def fast_sleep(delay: float) -> None:
        fake_clock.advance(delay)

    limiter = InMemoryKeyRateLimiter(
        total_rpm=30,
        poll_rpm=15,
        clock_mono=fake_clock.monotonic,
        sleep_fn=fast_sleep,
    )
    ka = hash_api_key("synth-key-a")
    kb = hash_api_key("synth-key-b")

    # Exhaust K_a poll lane (15 calls), 16th raises when deadline is tight.
    for _ in range(15):
        await limiter.acquire(ka, "poll", deadline_monotonic=fake_clock.monotonic() + 1.0)
    with pytest.raises(TmsRateLimitError):
        await limiter.acquire(ka, "poll", deadline_monotonic=fake_clock.monotonic() + 1.0)

    # K_a write lane STILL has headroom (15 calls left), proving priority lane!
    await limiter.acquire(ka, "write", deadline_monotonic=fake_clock.monotonic() + 1.0)

    # Marking K_a rate-limited does NOT pause K_b.
    await limiter.mark_rate_limited(ka, 30.0)
    await limiter.acquire(kb, "poll", deadline_monotonic=fake_clock.monotonic() + 1.0)

    # End-to-end 429 on poller persists retry_after_until across ticks.
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1"))
    tms_stub.inject_fault(
        "GET /v1/ndr",
        FaultAction(kind="status", status_code=429, headers={"Retry-After": "10"}),
    )
    client, _ = _make_client(tms_stub, rate_limiter=limiter, clock=fake_clock, max_retries=0)
    repo = InMemoryPollerRepo()
    res1 = await poll_open_ndrs(
        tms=client,
        repo=repo,
        clock=fake_clock,
        api_key="synth-key-a",
        api_key_hash=ka,
        tenant_scope="live:synth",
        budget_seconds=2.0,
    )
    assert res1.last_error == "rate_limit_exceeded"
    assert res1.paused_until is not None

    # Second tick immediately respects persisted cooldown without hitting TMS again.
    log_len_before = len(tms_stub.request_log)
    res2 = await poll_open_ndrs(
        tms=client,
        repo=repo,
        clock=fake_clock,
        api_key="synth-key-a",
        api_key_hash=ka,
        tenant_scope="live:synth",
    )
    assert res2.last_error == "rate_limit_cooldown"
    assert len(tms_stub.request_log) == log_len_before


async def test_tc03_retryable_vs_terminal_errors(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
) -> None:
    """TC-03: Retryable 5xx retries with backoff; terminal 4xx called exactly once."""
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1"))
    tms_stub.inject_fault("GET /v1/ndr", FaultAction(kind="status", status_code=500))
    tms_stub.inject_fault("GET /v1/ndr", FaultAction(kind="status", status_code=503))

    client, sleeps = _make_client(tms_stub, clock=fake_clock, max_retries=3)
    item = await client.get_ndr_by_awb("synth-key-a", "AWB1")
    assert item is not None
    assert item.awb == "AWB1"
    assert len(sleeps) == 2

    # Terminal 422 SUNDAY is NEVER retried
    tms_stub.request_log.clear()
    with pytest.raises(TmsValidationError) as exc_info:
        await client.execute_write_with_reconcile(
            "synth-key-a",
            awb="AWB1",
            action_type="reattempt",
            payload={"date": "2026-12-27", "slot": "morning"},  # Sunday!
            idempotency_key="k-sun-1",
        )
    assert exc_info.value.tms_code == "SUNDAY"
    post_calls = [r for r in tms_stub.request_log if r[0] == "POST"]
    assert len(post_calls) == 1

    # Terminal 401 is NEVER retried
    tms_stub.request_log.clear()
    with pytest.raises(TmsAuthError):
        await client.get_shipment("bad-key", "AWB1")
    assert len(tms_stub.request_log) == 1


async def test_tc04_a_to_b_to_a_idempotency_trap(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
) -> None:
    """TC-04 / TMS-Q1: Reusing key K1 after B silently drops A; distinct seq keys succeed."""
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1"))
    client, _ = _make_client(tms_stub, clock=fake_clock)

    payload_a = {"date": "2026-12-28", "slot": "morning"}
    payload_b = {"date": "2026-12-29", "slot": "evening"}

    await client.execute_write_with_reconcile(
        "synth-key-a",
        awb="AWB1",
        action_type="reattempt",
        payload=payload_a,
        idempotency_key="seq-1",
    )
    await client.execute_write_with_reconcile(
        "synth-key-a",
        awb="AWB1",
        action_type="reattempt",
        payload=payload_b,
        idempotency_key="seq-2",
    )
    # Prove stub reproduces the live trap if old key seq-1 were mistakenly reused:
    stale_res = await client.execute_write_with_reconcile(
        "synth-key-a",
        awb="AWB1",
        action_type="reattempt",
        payload=payload_a,
        idempotency_key="seq-1",
    )
    assert stale_res.shipment.next_attempt == payload_a  # cached lie!
    actual_after_stale = await client.get_shipment("synth-key-a", "AWB1")
    assert actual_after_stale.next_attempt == payload_b  # TMS actually kept B!

    # Fresh key seq-3 applies A cleanly:
    await client.execute_write_with_reconcile(
        "synth-key-a",
        awb="AWB1",
        action_type="reattempt",
        payload=payload_a,
        idempotency_key="seq-3",
    )
    final = await client.get_shipment("synth-key-a", "AWB1")
    assert final.next_attempt == payload_a


@pytest.mark.parametrize(
    ("action_type", "payload", "expected_status"),
    [
        ("reattempt", {"date": "2026-12-28", "slot": "morning"}, "REATTEMPT_SCHEDULED"),
        (
            "address_update",
            {
                "line1": "99 Updated St",
                "landmark": "Near Park",
                "city": "Bengaluru",
                "pincode": "560038",
            },
            "NDR",  # TMS-Q3 quirk!
        ),
        ("prepaid", {"mode": "prepaid"}, "NDR"),  # TMS-Q3 quirk!
        ("rto", {"reason": "customer_refused"}, "RTO_CONFIRMED"),
    ],
)
async def test_tc05_commit_then_drop_reconciles_without_dup_post(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
    action_type: Any,
    payload: dict[str, Any],
    expected_status: str,
) -> None:
    """TC-05 / TMS-Q3: Commit-then-drop reconciles via field + timeline (0 dup POSTs)."""
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1"))
    endpoint_map = {
        "reattempt": "reattempt",
        "address_update": "address",
        "prepaid": "payment-mode",
        "rto": "rto",
    }
    tms_stub.inject_fault(
        f"POST /v1/shipments/AWB1/{endpoint_map[action_type]}",
        FaultAction(kind="commit_then_drop"),
    )

    client, _ = _make_client(tms_stub, clock=fake_clock)
    res = await client.execute_write_with_reconcile(
        "synth-key-a",
        awb="AWB1",
        action_type=action_type,
        payload=payload,
        idempotency_key=f"idem-{action_type}",
    )

    assert res.reconciled is True
    assert res.shipment.status == expected_status
    assert is_write_applied(action_type, payload, res.shipment) is True
    post_calls = [r for r in tms_stub.request_log if r[0] == "POST"]
    assert len(post_calls) == 1  # zero duplicate POSTs!


async def test_tc05_missing_after_timeout_retries_same_key_then_uncertain(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
) -> None:
    """TC-05: When write is NOT applied after timeout, retry uses EXACT same Idempotency-Key."""
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1"))
    tms_stub.inject_fault("POST /v1/shipments/AWB1/reattempt", FaultAction(kind="timeout"))
    client, _ = _make_client(tms_stub, clock=fake_clock, max_retries=2)

    res = await client.execute_write_with_reconcile(
        "synth-key-a",
        awb="AWB1",
        action_type="reattempt",
        payload={"date": "2026-12-28", "slot": "evening"},
        idempotency_key="same-key-42",
    )
    assert res.reconciled is False
    post_keys = [r[2] for r in tms_stub.request_log if r[0] == "POST"]
    assert post_keys == ["same-key-42", "same-key-42"]

    # Exhausting retries raises TmsOutcomeUncertainError carrying the same key.
    tms_stub.inject_fault("POST /v1/shipments/AWB1/rto", FaultAction(kind="timeout"))
    client_zero, _ = _make_client(tms_stub, clock=fake_clock, max_retries=0)
    with pytest.raises(TmsOutcomeUncertainError) as exc_info:
        await client_zero.execute_write_with_reconcile(
            "synth-key-a",
            awb="AWB1",
            action_type="rto",
            payload={"reason": "customer_refused"},
            idempotency_key="stuck-key-9",
        )
    assert exc_info.value.idempotency_key == "stuck-key-9"


async def test_tms_q4_pincode_and_q2_per_awb_opt_out_and_ssrf_redirect(
    tms_stub: SyntheticTmsStub,
    fake_clock: FakeClock,
) -> None:
    """Verify TMS-Q4 pincode booleans, TMS-Q2 per-AWB opt-out, and redirect refusal."""
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N1", awb="AWB1", phone="9876543210"))
    tms_stub.seed_ndr(make_synthetic_ndr(ndr_id="N2", awb="AWB2", phone="9876543210"))
    client, _ = _make_client(tms_stub, clock=fake_clock)

    ok_pin = await client.check_pincode("synth-key-a", "560038")
    assert ok_pin.valid is True and ok_pin.serviceable is True and ok_pin.is_usable is True

    bad_pin = await client.check_pincode("synth-key-a", "41102")
    assert bad_pin.valid is False and bad_pin.serviceable is False and bad_pin.is_usable is False

    unserv_pin = await client.check_pincode("synth-key-a", "999999")
    assert unserv_pin.valid is True
    assert unserv_pin.serviceable is False
    assert unserv_pin.is_usable is False

    # TMS-Q2: opting out AWB1 does NOT opt out AWB2 sharing the same phone on TMS
    await client.execute_write_with_reconcile(
        "synth-key-a", awb="AWB1", action_type="opt_out", payload={}, idempotency_key="opt-1"
    )
    with pytest.raises(TmsOptedOutError):
        await client.execute_write_with_reconcile(
            "synth-key-a",
            awb="AWB1",
            action_type="reattempt",
            payload={"date": "2026-12-28", "slot": "morning"},
            idempotency_key="after-opt",
        )
    awb2_state = await client.get_shipment("synth-key-a", "AWB2")
    assert awb2_state.opted_out is False

    # Redirect refused so Bearer token can never leak cross-origin
    tms_stub.inject_fault("GET /v1/shipments/AWB2", FaultAction(kind="redirect"))
    with pytest.raises(TmsTerminalError) as exc_info:
        await client.get_shipment("synth-key-a", "AWB2")
    assert exc_info.value.tms_code == "TMS_REDIRECT_BLOCKED"

    # Guard against unused asyncio import lint
    await asyncio.sleep(0)
