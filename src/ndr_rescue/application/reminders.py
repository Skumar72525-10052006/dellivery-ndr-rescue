"""Background tick orchestrator: poll (live only), reap, remind, and reconcile stuck writes."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from ndr_rescue.adapters.postgres_repos import (
    PostgresPollerRepo,
    PostgresWorkflowRepo,
)
from ndr_rescue.adapters.rate_limiter import hash_api_key
from ndr_rescue.adapters.tms_client import is_write_applied
from ndr_rescue.application.poller import poll_open_ndrs
from ndr_rescue.application.ports import ClockPort, TmsGatewayPort, WriteActionType
from ndr_rescue.domain.errors import TmsError
from ndr_rescue.domain.templates import render_template

MAX_RECONCILE_ATTEMPTS = 5
MAX_UNRESOLVED_AGE = timedelta(hours=24)

_VALID_ACTIONS: dict[str, WriteActionType] = {
    "reattempt": "reattempt",
    "address_update": "address_update",
    "prepaid": "prepaid",
    "rto": "rto",
    "opt_out": "opt_out",
}
_DONE_TEMPLATE_BY_ACTION: dict[WriteActionType, str] = {
    "reattempt": "write_done_reattempt",
    "address_update": "write_done_address",
    "prepaid": "write_done_prepaid",
    "rto": "write_done_rto",
}


def _render_reconciled_reply(
    action: WriteActionType,
    *,
    awb: str,
    language: str,
    payload: dict[str, Any],
    payment_link: str | None,
) -> tuple[str | None, str | None]:
    tpl_key = _DONE_TEMPLATE_BY_ACTION.get(action)
    if tpl_key is None:
        return (None, None)
    lang_code: Any = language if language in {"en", "hi", "hinglish", "ta"} else "en"
    text, _ = render_template(
        tpl_key,
        lang_code,
        awb=awb,
        date=payload.get("date", ""),
        slot=payload.get("slot", ""),
        city=payload.get("city", ""),
        pincode=payload.get("pincode", ""),
        payment_link=payment_link or "",
    )
    return (tpl_key, text)


async def run_internal_tick(
    *,
    repo: PostgresWorkflowRepo,
    poller_repo: PostgresPollerRepo | None,
    tms: TmsGatewayPort,
    clock: ClockPort,
    live_tms_api_key: str = "",
    max_poll_pages: int = 5,
) -> dict[str, int]:
    """Run one bounded, idempotent /internal/tick pass (never polls eval keys!)."""
    polled = 0
    dead_lettered = 0

    if live_tms_api_key and poller_repo is not None:
        key_hash = hash_api_key(live_tms_api_key)
        summary = await poll_open_ndrs(
            tms=tms,
            repo=poller_repo,
            clock=clock,
            api_key=live_tms_api_key,
            api_key_hash=key_hash,
            tenant_scope=f"live:{key_hash[:16]}",
            max_pages=max_poll_pages,
        )
        polled = summary.events_inserted
        dead_lettered = summary.dead_lettered

    reaped = await repo.reap_stale_inbound_requests()
    reminders_sent, reminders_skipped = await repo.claim_due_reminders()
    reminders_escalated = await repo.escalate_unanswered_reminders()

    writes_reconciled = 0
    writes_escalated = 0
    now_utc = clock.now_utc()
    unresolved = await repo.list_unresolved_writes(limit=20)
    deadline = clock.monotonic() + 18.0

    for row in unresolved:
        if clock.monotonic() >= deadline:
            break
        action = _VALID_ACTIONS.get(row.action_type)
        if action is None:
            continue
        age = now_utc - row.created_at
        exhausted = (row.attempt_count >= MAX_RECONCILE_ATTEMPTS) or (age >= MAX_UNRESOLVED_AGE)
        try:
            shipment = await tms.get_shipment(
                row.tms_api_key,
                row.awb,
                deadline_monotonic=deadline,
            )
            if is_write_applied(action, row.payload, shipment):
                tpl_key, tpl_text = _render_reconciled_reply(
                    action,
                    awb=row.awb,
                    language=row.language,
                    payload=row.payload,
                    payment_link=shipment.payment_link,
                )
                await repo.update_reconciled_write(
                    row,
                    status="SUCCEEDED",
                    reply_template_key=tpl_key,
                    reply_text=tpl_text,
                    payment_link=shipment.payment_link,
                )
                writes_reconciled += 1
                continue
            if exhausted:
                await repo.update_reconciled_write(
                    row,
                    status="FAILED",
                    error_code="reconcile_exhausted",
                    escalate=True,
                )
                writes_escalated += 1
                continue
            # Missing on TMS -> retry with the EXACT same idempotency_key!
            write_res = await tms.execute_write_with_reconcile(
                row.tms_api_key,
                awb=row.awb,
                action_type=action,
                payload=row.payload,
                idempotency_key=row.idempotency_key,
                deadline_monotonic=deadline,
            )
            tpl_key, tpl_text = _render_reconciled_reply(
                action,
                awb=row.awb,
                language=row.language,
                payload=row.payload,
                payment_link=write_res.payment_link,
            )
            await repo.update_reconciled_write(
                row,
                status="SUCCEEDED",
                reply_template_key=tpl_key,
                reply_text=tpl_text,
                payment_link=write_res.payment_link,
            )
            writes_reconciled += 1
        except TmsError as exc:
            if exhausted:
                await repo.update_reconciled_write(
                    row,
                    status="FAILED",
                    error_code="reconcile_exhausted",
                    escalate=True,
                )
                writes_escalated += 1
            else:
                await repo.update_reconciled_write(
                    row,
                    status="RECONCILING",
                    error_code=exc.code,
                    escalate=False,
                )

    result: dict[str, Any] = {
        "polled": polled,
        "dead_lettered": dead_lettered,
        "reaped_requests": reaped,
        "reminders_sent": reminders_sent,
        "reminders_skipped": reminders_skipped,
        "reminders_escalated": reminders_escalated,
        "writes_reconciled": writes_reconciled,
        "writes_escalated": writes_escalated,
    }
    return {k: int(v) for k, v in result.items()}
