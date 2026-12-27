"""Shared turn orchestrator used by BOTH /api/eval/* and /api/chat/* (zero drift!)."""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import replace
from typing import Any
from uuid import uuid4

from ndr_rescue.adapters.logging import RedactedJsonLogger
from ndr_rescue.adapters.postgres_repos import (
    ClaimedConversation,
    PostgresWorkflowRepo,
    hash_session_token,
)
from ndr_rescue.adapters.rate_limiter import hash_api_key
from ndr_rescue.application.ports import ClockPort, TmsGatewayPort
from ndr_rescue.config.brand_loader import resolve_brand
from ndr_rescue.domain.clock import IST, format_valid_window_summary
from ndr_rescue.domain.errors import (
    AppError,
    TmsError,
    TmsOptedOutError,
    TmsOutcomeUncertainError,
    TmsValidationError,
)
from ndr_rescue.domain.models import BrandConfig, ConversationState
from ndr_rescue.domain.state_machine import TurnContext, build_opener, evaluate_turn
from ndr_rescue.domain.templates import DEFAULT_SLOTS_LABEL, render_template

_OUTCOME_TO_DONE_TEMPLATE: dict[str, str] = {
    "reattempt": "write_done_reattempt",
    "address_update": "write_done_address",
    "prepaid": "write_done_prepaid",
    "rto": "write_done_rto",
}


class ConversationOrchestrator:
    """Executes start/turn use cases with fenced leases and zero DB locks across HTTP."""

    def __init__(
        self,
        *,
        repo: PostgresWorkflowRepo,
        tms: TmsGatewayPort,
        clock: ClockPort,
        brands: dict[str, BrandConfig],
        turn_budget_seconds: float = 24.0,
        lease_wait_seconds: float = 3.5,
        logger: RedactedJsonLogger | None = None,
    ) -> None:
        self._repo = repo
        self._tms = tms
        self._clock = clock
        self._brands = brands
        self._budget = turn_budget_seconds
        self._lease_wait = lease_wait_seconds
        self._logger = logger or RedactedJsonLogger("ndr_rescue.orchestrator")

    async def start_conversation(
        self,
        *,
        awb: str,
        tms_api_key: str,
        is_eval: bool,
        issue_session_token: bool = False,
    ) -> dict[str, Any]:
        """Start an NDR rescue conversation reading the NDR from TMS first (no DB lock)."""
        deadline = self._clock.monotonic() + self._budget
        event = await self._tms.get_ndr_by_awb(tms_api_key, awb, deadline_monotonic=deadline)
        if event is None:
            raise AppError("not_found", "NDR not found for shipment.", http_status=404)

        key_hash = hash_api_key(tms_api_key)
        tenant_scope = f"eval:{key_hash[:16]}" if is_eval else f"live:{key_hash[:16]}"
        brand = resolve_brand(event.brand, self._brands)

        phone_hash, _ = await self._repo.upsert_shipment_and_ndr(tenant_scope, event)
        opted_out = await self._repo.is_globally_opted_out(
            tenant_scope, phone_hash, is_eval=is_eval
        )
        if opted_out:
            # Strict suppression: never open a fresh outreach thread to an opted-out phone!
            return {
                "conversation_id": f"suppressed_{uuid4().hex[:12]}",
                "messages": [],
                "suppressed": True,
            }

        opener_key, opener_text, used_lang = build_opener(
            awb=event.awb,
            reason_code=event.reason_code,
            cod_amount_inr=event.cod_amount_inr,
            city=event.address.city,
            preferred_language=event.customer.preferred_language,
            brand=brand,
        )
        conv_id = f"conv_{uuid4().hex[:16]}"
        raw_session_token = secrets.token_urlsafe(32) if issue_session_token else None
        token_hash = hash_session_token(raw_session_token) if raw_session_token else None

        actual_id, msgs, _created = await self._repo.create_or_get_active_conversation(
            conversation_id=conv_id,
            tenant_scope=tenant_scope,
            awb=event.awb,
            is_eval=is_eval,
            reason_code=event.reason_code,
            tms_api_key=tms_api_key,
            language=used_lang,
            opener_template_key=opener_key,
            opener_text=opener_text,
            reminder_hours=brand.reminder_hours,
            session_token_hash=token_hash,
            now_utc=self._clock.now_utc(),
        )
        self._logger.info(
            "conversation_started",
            conversation_id=actual_id,
            awb=event.awb,
            language=used_lang,
            status_code=200,
        )
        result: dict[str, Any] = {
            "conversation_id": actual_id,
            "messages": [{"text": m} for m in msgs],
        }
        if raw_session_token is not None:
            result["session_token"] = raw_session_token
        return result

    async def handle_message(
        self,
        *,
        conversation_id: str,
        raw_text: str,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Run one synchronous inbound turn through the shared hexagonal wrapper."""
        t0 = time.perf_counter()
        deadline = self._clock.monotonic() + self._budget
        worker_id = f"w_{uuid4().hex[:8]}"

        # 0) Handle suppressed conversations created after global STOP cleanly.
        if conversation_id.startswith("suppressed_"):
            return {"messages": [], "opted_out": True, "state": "OPTED_OUT"}

        # 1) Claim X-Request-Id BEFORE acting (when supplied).
        if request_id:
            claim = await self._repo.claim_inbound_request(conversation_id, request_id)
            if claim.outcome == "replay" and claim.response_json is not None:
                return claim.response_json
            if claim.outcome == "in_progress":
                raise AppError(
                    "conversation_busy",
                    "A request with this X-Request-Id is already processing.",
                    http_status=409,
                    retryable=True,
                )

        # 2) Acquire short turn lease with bounded wait (2-5s) before 409 conversation_busy.
        claimed: ClaimedConversation | None = None
        wait_until = self._clock.monotonic() + self._lease_wait
        while True:
            claimed = await self._repo.acquire_turn_lease(conversation_id, worker_id)
            if claimed is not None:
                break
            if self._clock.monotonic() >= wait_until:
                if request_id:
                    await self._repo.complete_inbound_request(
                        conversation_id,
                        request_id,
                        {"messages": []},
                        status="FAILED",
                    )
                raise AppError(
                    "conversation_busy",
                    "Another message is still processing for this conversation.",
                    http_status=409,
                    retryable=True,
                )
            await asyncio.sleep(0.15)

        try:
            response_body = await self._process_claimed_turn(
                claimed,
                raw_text=raw_text,
                request_id=request_id,
                deadline=deadline,
            )
            if request_id:
                await self._repo.complete_inbound_request(
                    conversation_id, request_id, response_body, status="COMPLETED"
                )
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            self._logger.info(
                "turn_completed",
                request_id=request_id,
                conversation_id=conversation_id,
                awb=claimed.awb,
                latency_ms=elapsed_ms,
            )
            return response_body
        except Exception:
            await self._repo.release_lease(conversation_id, claimed.fencing_token)
            if request_id:
                await self._repo.complete_inbound_request(
                    conversation_id, request_id, {"messages": []}, status="FAILED"
                )
            raise

    async def _process_claimed_turn(
        self,
        claimed: ClaimedConversation,
        *,
        raw_text: str,
        request_id: str | None,
        deadline: float,
    ) -> dict[str, Any]:
        # Record inbound message (encrypted; preview redacted).
        await self._repo.record_inbound_message(
            claimed.conversation_id, raw_text, request_id=request_id
        )

        brand = resolve_brand(claimed.brand_id, self._brands)
        now_ist = self._clock.now_utc().astimezone(IST)
        ctx = TurnContext(
            awb=claimed.awb,
            reason_code=claimed.reason_code,
            cod_amount_inr=claimed.cod_amount_inr,
            shipment_city=claimed.shipment_city,
            shipment_pincode=claimed.shipment_pincode,
            state=claimed.state,
            language=claimed.language,
            opted_out=claimed.opted_out,
            takeover_active=claimed.takeover_active,
            has_unresolved_write=claimed.has_unresolved_write,
            pending_confirmation=claimed.pending_confirmation,
            brand=brand,
            clarify_count=claimed.clarify_count,
        )

        decision = evaluate_turn(ctx, raw_text, now_ist)

        # Optional TMS pincode check (no DB lock held across HTTP!).
        if decision.needs_pincode_check is not None:
            pin_check = await self._tms.check_pincode(
                claimed.tms_api_key,
                decision.needs_pincode_check,
                deadline_monotonic=deadline,
            )
            decision = evaluate_turn(
                replace(
                    ctx,
                    pincode_valid=pin_check.valid,
                    pincode_serviceable=pin_check.serviceable,
                ),
                raw_text,
                now_ist,
            )

        # Opt-out trigger: commit local suppression FIRST, then sync TMS opt_out best-effort!
        if decision.opt_out_triggered:
            await self._repo.commit_non_write_turn(
                claimed,
                next_state="OPTED_OUT",
                language=decision.language,
                template_key=None,
                reply_text=None,
                pending=None,
                event_type=decision.event_type,
                intent_id=decision.intent_id,
                opt_out_triggered=True,
                clear_reminder=True,
            )
            await self._sync_opt_out_best_effort(claimed, deadline=deadline)
            return {
                "messages": [],
                "opted_out": True,
                "takeover_active": False,
                "state": "OPTED_OUT",
            }

        # Non-write turn (clarify / confirm / redirect / no_promise / abuse / takeover / silent).
        if decision.write_instruction is None:
            committed = await self._repo.commit_non_write_turn(
                claimed,
                next_state=decision.next_state,
                language=decision.language,
                template_key=decision.template_key,
                reply_text=decision.reply_text,
                pending=decision.pending_confirmation,
                event_type=decision.event_type,
                intent_id=decision.intent_id,
                clear_reminder=decision.clear_reminder,
            )
            if not committed:
                return {
                    "messages": [],
                    "opted_out": claimed.opted_out,
                    "takeover_active": True,
                    "state": claimed.state,
                }
            if decision.reply_text is None:
                return {
                    "messages": [],
                    "opted_out": decision.next_state == "OPTED_OUT",
                    "takeover_active": claimed.takeover_active,
                    "state": decision.next_state,
                }
            return {
                "messages": [{"text": decision.reply_text}],
                "opted_out": False,
                "takeover_active": False,
                "state": decision.next_state,
            }

        # Confirmed TMS write: fenced pre-write tx -> HTTP -> fenced post-write tx.
        write = decision.write_instruction
        seq, idem_key = await self._repo.begin_fenced_write(
            claimed,
            action_type=write.outcome_type,
            payload=write.payload,
        )
        try:
            write_res = await self._tms.execute_write_with_reconcile(
                claimed.tms_api_key,
                awb=claimed.awb,
                action_type=write.outcome_type,
                payload=write.payload,
                idempotency_key=idem_key,
                deadline_monotonic=deadline,
            )
        except TmsOptedOutError:
            await self._repo.complete_fenced_write(
                claimed,
                action_seq=seq,
                action_type=write.outcome_type,
                status="FAILED",
                next_state="OPTED_OUT",
                language=decision.language,
                template_key=None,
                reply_text=None,
                error_code="OPTED_OUT",
                tms_opted_out=True,
                payload=write.payload,
            )
            return {
                "messages": [],
                "opted_out": True,
                "takeover_active": False,
                "state": "OPTED_OUT",
            }
        except TmsValidationError as exc:
            tpl_key = (
                "invalid_date_sunday" if exc.tms_code == "SUNDAY" else "address_pin_invalid"
            )
            reply, used_lang = render_template(
                tpl_key,
                decision.language,
                tone=brand.tone,
                awb=claimed.awb,
                brand=brand.display_name,
                cod_amount=f"{claimed.cod_amount_inr:.0f}",
                slots=DEFAULT_SLOTS_LABEL,
                valid_window=format_valid_window_summary(now_ist),
                pincode=str(write.payload.get("pincode", "")),
            )
            await self._repo.complete_fenced_write(
                claimed,
                action_seq=seq,
                action_type=write.outcome_type,
                status="FAILED",
                next_state="OPEN",
                language=used_lang,
                template_key=tpl_key,
                reply_text=reply,
                error_code=exc.tms_code,
                payload=write.payload,
            )
            return {"messages": [{"text": reply}], "opted_out": False, "state": "OPEN"}
        except TmsOutcomeUncertainError:
            reply, used_lang = render_template(
                "write_error_escalated",
                decision.language,
                tone=brand.tone,
                awb=claimed.awb,
            )
            await self._repo.complete_fenced_write(
                claimed,
                action_seq=seq,
                action_type=write.outcome_type,
                status="PENDING_WRITE",  # keeps partial unique index blocking 2nd write!
                next_state="PENDING_WRITE",
                language=used_lang,
                template_key="write_error_escalated",
                reply_text=reply,
                error_code="write_outcome_uncertain",
                payload=write.payload,
            )
            return {"messages": [{"text": reply}], "opted_out": False, "state": "PENDING_WRITE"}
        except TmsError as exc:
            reply, used_lang = render_template(
                "write_error_escalated",
                decision.language,
                tone=brand.tone,
                awb=claimed.awb,
            )
            await self._repo.complete_fenced_write(
                claimed,
                action_seq=seq,
                action_type=write.outcome_type,
                status="FAILED",
                next_state="ESCALATED_TO_OPS",
                language=used_lang,
                template_key="write_error_escalated",
                reply_text=reply,
                error_code=exc.code,
                payload=write.payload,
            )
            return {
                "messages": [{"text": reply}],
                "opted_out": False,
                "state": "ESCALATED_TO_OPS",
            }

        done_key = _OUTCOME_TO_DONE_TEMPLATE[write.outcome_type]
        done_params: dict[str, object] = {
            "awb": claimed.awb,
            "date": write.payload.get("date", ""),
            "slot": write.payload.get("slot", ""),
            "city": write.payload.get("city", claimed.shipment_city),
            "pincode": write.payload.get("pincode", claimed.shipment_pincode),
            "payment_link": write_res.payment_link or "",
        }
        reply, used_lang = render_template(
            done_key, decision.language, tone=brand.tone, **done_params
        )
        next_state: ConversationState = (
            "RTO_CONFIRMED" if write.outcome_type == "rto" else "RESOLVED"
        )
        await self._repo.complete_fenced_write(
            claimed,
            action_seq=seq,
            action_type=write.outcome_type,
            status="SUCCEEDED",
            next_state=next_state,
            language=used_lang,
            template_key=done_key,
            reply_text=reply,
            reconciled=write_res.reconciled,
            payment_link=write_res.payment_link,
            payload=write.payload,
        )
        return {"messages": [{"text": reply}], "opted_out": False, "state": next_state}

    async def _sync_opt_out_best_effort(
        self,
        claimed: ClaimedConversation,
        *,
        deadline: float,
    ) -> None:
        """Sync STOP to TMS in its own non-blocking opt_out lane (never blocks local silence)."""
        try:
            idem_key = f"opt_out:{claimed.conversation_id}:{claimed.awb}"
            await self._tms.execute_write_with_reconcile(
                claimed.tms_api_key,
                awb=claimed.awb,
                action_type="opt_out",
                payload={},
                idempotency_key=idem_key,
                deadline_monotonic=deadline,
            )
        except TmsError as exc:
            self._logger.warning(
                "opt_out_tms_sync_deferred",
                conversation_id=claimed.conversation_id,
                awb=claimed.awb,
                error_code=exc.code,
            )
