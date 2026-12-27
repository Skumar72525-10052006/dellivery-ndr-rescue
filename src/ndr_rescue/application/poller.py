"""Resilient paginated NDR polling use case (no concrete adapter imports)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from ndr_rescue.application.ports import ClockPort, PollerRepoPort, TmsGatewayPort
from ndr_rescue.domain.errors import TmsError, TmsRateLimitError


@dataclass(frozen=True, slots=True)
class PollRunSummary:
    pages_fetched: int
    events_inserted: int
    events_skipped: int
    dead_lettered: int
    next_page: int
    paused_until: datetime | None = None
    last_error: str | None = None


async def poll_open_ndrs(
    *,
    tms: TmsGatewayPort,
    repo: PollerRepoPort,
    clock: ClockPort,
    api_key: str,
    api_key_hash: str,
    tenant_scope: str,
    per_page: int = 50,
    max_pages: int = 10,
    budget_seconds: float = 20.0,
) -> PollRunSummary:
    """Poll open NDR pages up to max_pages/budget, persisting cursor and dead-letters.

    - Respects persisted retry_after_until cooldown across cron ticks.
    - Wraps next_page back to 1 when TMS returns next_page=None.
    - Quarantines malformed rows without aborting the rest of a 50-row page.
    - Never run this on eval tenant keys (would drain their 30 rpm budget).
    """
    now_utc = clock.now_utc()
    cursor = await repo.get_cursor(api_key_hash, tenant_scope)
    if cursor.retry_after_until is not None and cursor.retry_after_until > now_utc:
        return PollRunSummary(
            pages_fetched=0,
            events_inserted=0,
            events_skipped=0,
            dead_lettered=0,
            next_page=cursor.next_page,
            paused_until=cursor.retry_after_until,
            last_error="rate_limit_cooldown",
        )

    deadline_mono = clock.monotonic() + budget_seconds
    current_page = max(1, cursor.next_page)
    pages_fetched = 0
    events_inserted = 0
    events_skipped = 0
    dead_lettered = 0

    for _ in range(max_pages):
        if clock.monotonic() >= deadline_mono:
            break
        try:
            page_dto = await tms.list_open_ndrs(
                api_key,
                page=current_page,
                per_page=per_page,
                deadline_monotonic=deadline_mono,
            )
        except TmsRateLimitError as exc:
            paused_until = clock.now_utc() + timedelta(seconds=exc.retry_after_seconds)
            await repo.save_cursor(
                api_key_hash,
                tenant_scope,
                next_page=current_page,
                polled_at=clock.now_utc(),
                retry_after_until=paused_until,
                last_error=exc.code,
            )
            return PollRunSummary(
                pages_fetched=pages_fetched,
                events_inserted=events_inserted,
                events_skipped=events_skipped,
                dead_lettered=dead_lettered,
                next_page=current_page,
                paused_until=paused_until,
                last_error=exc.code,
            )
        except TmsError as exc:
            await repo.save_cursor(
                api_key_hash,
                tenant_scope,
                next_page=current_page,
                polled_at=clock.now_utc(),
                retry_after_until=None,
                last_error=exc.code,
            )
            return PollRunSummary(
                pages_fetched=pages_fetched,
                events_inserted=events_inserted,
                events_skipped=events_skipped,
                dead_lettered=dead_lettered,
                next_page=current_page,
                last_error=exc.code,
            )

        pages_fetched += 1
        for bad_row in page_dto.dead_letters:
            await repo.quarantine_dead_letter(tenant_scope, bad_row)
            dead_lettered += 1

        for event in page_dto.events:
            inserted = await repo.upsert_ndr_event(tenant_scope, event)
            if inserted:
                events_inserted += 1
            else:
                events_skipped += 1

        # Wrap to page 1 when the feed finishes so future ticks catch new NDRs.
        next_page = page_dto.next_page if page_dto.next_page is not None else 1
        await repo.save_cursor(
            api_key_hash,
            tenant_scope,
            next_page=next_page,
            polled_at=clock.now_utc(),
            retry_after_until=None,
            last_error=None,
        )
        current_page = next_page
        if page_dto.next_page is None:
            break

    return PollRunSummary(
        pages_fetched=pages_fetched,
        events_inserted=events_inserted,
        events_skipped=events_skipped,
        dead_lettered=dead_lettered,
        next_page=current_page,
    )
