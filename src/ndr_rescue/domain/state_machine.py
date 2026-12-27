"""Pure conversation state machine (zero DB, HTTP, or framework imports)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from ndr_rescue.domain.clock import (
    IST,
    SlotLiteral,
    available_slots_for_date,
    format_valid_window_summary,
    is_valid_reattempt_slot,
    valid_reattempt_dates,
)
from ndr_rescue.domain.intent import ClassificationResult, classify_message
from ndr_rescue.domain.models import (
    BrandConfig,
    ConversationState,
    LanguageCode,
    OutcomeType,
    PendingConfirmation,
    Pincode,
    ReasonCode,
)
from ndr_rescue.domain.templates import DEFAULT_SLOTS_LABEL, city_fallback_language, render_template

MAX_CLARIFY_TURNS = 2

_OPENER_BY_REASON: dict[ReasonCode, str] = {
    "CUSTOMER_NOT_REACHABLE": "opener_not_reachable",
    "ADDRESS_ISSUE": "opener_address_issue",
    "FUTURE_DELIVERY_REQUESTED": "opener_future_delivery",
    "CUSTOMER_REFUSED": "opener_customer_refused",
    "COD_NOT_READY": "opener_cod_not_ready",
}


@dataclass(frozen=True, slots=True)
class TurnContext:
    """Read-only snapshot passed into the pure turn evaluator."""

    awb: str
    reason_code: ReasonCode
    cod_amount_inr: Decimal
    shipment_city: str
    shipment_pincode: str
    state: ConversationState
    language: LanguageCode
    opted_out: bool
    takeover_active: bool
    has_unresolved_write: bool
    pending_confirmation: PendingConfirmation | None
    brand: BrandConfig
    clarify_count: int = 0
    pincode_serviceable: bool | None = None
    pincode_valid: bool | None = None


@dataclass(frozen=True, slots=True)
class WriteInstruction:
    outcome_type: OutcomeType
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class TurnDecision:
    next_state: ConversationState
    language: LanguageCode
    template_key: str | None
    reply_text: str | None
    pending_confirmation: PendingConfirmation | None
    write_instruction: WriteInstruction | None
    event_type: str
    intent_id: str
    opt_out_triggered: bool = False
    needs_pincode_check: str | None = None
    clear_reminder: bool = False
    clarify_count: int = 0


def build_opener(
    *,
    awb: str,
    reason_code: ReasonCode,
    cod_amount_inr: Decimal,
    city: str,
    preferred_language: LanguageCode | None,
    brand: BrandConfig,
) -> tuple[str, str, LanguageCode]:
    """Build the initial NDR outreach message respecting G2 tone & city fallback."""
    if preferred_language is not None and preferred_language in brand.languages:
        lang = preferred_language
    else:
        lang = city_fallback_language(city, brand.languages)
    key = _OPENER_BY_REASON[reason_code]
    text, used_lang = render_template(
        key,
        lang,
        tone=brand.tone,
        brand=brand.display_name,
        awb=awb,
        cod_amount=f"{cod_amount_inr:.0f}",
        slots=DEFAULT_SLOTS_LABEL,
    )
    return (key, text, used_lang)


def _format_slots(slots: tuple[SlotLiteral, ...]) -> str:
    return " / ".join(slots) if slots else DEFAULT_SLOTS_LABEL


def _render_decision(
    ctx: TurnContext,
    *,
    next_state: ConversationState,
    lang: LanguageCode,
    template_key: str,
    pending: PendingConfirmation | None = None,
    write: WriteInstruction | None = None,
    event_type: str,
    intent_id: str,
    clear_reminder: bool = False,
    clarify_count: int = 0,
    **template_params: object,
) -> TurnDecision:
    params: dict[str, object] = {
        "awb": ctx.awb,
        "brand": ctx.brand.display_name,
        "cod_amount": f"{ctx.cod_amount_inr:.0f}",
        "slots": DEFAULT_SLOTS_LABEL,
        **template_params,
    }
    text, used_lang = render_template(template_key, lang, tone=ctx.brand.tone, **params)
    return TurnDecision(
        next_state=next_state,
        language=used_lang,
        template_key=template_key,
        reply_text=text,
        pending_confirmation=pending,
        write_instruction=write,
        event_type=event_type,
        intent_id=intent_id,
        clear_reminder=clear_reminder,
        clarify_count=clarify_count,
    )


def _handle_confirmed_write(
    ctx: TurnContext,
    lang: LanguageCode,
    now_ist: datetime,
) -> TurnDecision:
    pending = ctx.pending_confirmation
    if pending is None:
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="clarify",
            event_type="confirm_missing_pending",
            intent_id="confirm_yes",
        )

    outcome = pending.outcome_type
    payload = dict(pending.payload)

    if outcome not in ctx.brand.allowed_actions:
        return _render_decision(
            ctx,
            next_state="ESCALATED_TO_OPS",
            lang=lang,
            template_key="write_error_escalated",
            pending=None,
            event_type="action_disallowed_by_brand",
            intent_id="confirm_yes",
            clear_reminder=True,
        )

    if outcome == "reattempt":
        target_date = date.fromisoformat(str(payload["date"]))
        slot_val = str(payload["slot"])
        if slot_val not in {"morning", "afternoon", "evening"}:
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="ask_slot_only",
                event_type="validation_rejected_slot",
                intent_id="confirm_yes",
                date=target_date.isoformat(),
            )
        slot: SlotLiteral = (
            "morning"
            if slot_val == "morning"
            else ("afternoon" if slot_val == "afternoon" else "evening")
        )
        ok, reason = is_valid_reattempt_slot(target_date, slot, now_ist)
        if not ok:
            if reason == "same_day_slot_passed":
                remaining = available_slots_for_date(target_date, now_ist)
                if remaining:
                    return _render_decision(
                        ctx,
                        next_state="OPEN",
                        lang=lang,
                        template_key="ask_slot_only",
                        event_type="validation_rejected_expired_slot",
                        intent_id="confirm_yes",
                        date=target_date.isoformat(),
                        slots=_format_slots(remaining),
                    )
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="invalid_date_sunday",
                event_type="validation_rejected_date",
                intent_id="confirm_yes",
                valid_window=format_valid_window_summary(now_ist),
            )
        return TurnDecision(
            next_state="PENDING_WRITE",
            language=lang,
            template_key=None,
            reply_text=None,
            pending_confirmation=pending,
            write_instruction=WriteInstruction(outcome_type="reattempt", payload=payload),
            event_type="write_confirmed_reattempt",
            intent_id="confirm_yes",
            clear_reminder=True,
        )

    if outcome == "address_update":
        if not str(payload.get("city", "")).strip():
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="ask_address_details",
                event_type="validation_rejected_missing_city",
                intent_id="confirm_yes",
            )
        return TurnDecision(
            next_state="PENDING_WRITE",
            language=lang,
            template_key=None,
            reply_text=None,
            pending_confirmation=pending,
            write_instruction=WriteInstruction(outcome_type="address_update", payload=payload),
            event_type="write_confirmed_address",
            intent_id="confirm_yes",
            clear_reminder=True,
        )

    if outcome == "prepaid":
        return TurnDecision(
            next_state="PENDING_WRITE",
            language=lang,
            template_key=None,
            reply_text=None,
            pending_confirmation=pending,
            write_instruction=WriteInstruction(
                outcome_type="prepaid", payload={"mode": "prepaid"}
            ),
            event_type="write_confirmed_prepaid",
            intent_id="confirm_yes",
            clear_reminder=True,
        )

    return TurnDecision(
        next_state="PENDING_WRITE",
        language=lang,
        template_key=None,
        reply_text=None,
        pending_confirmation=pending,
        write_instruction=WriteInstruction(outcome_type="rto", payload=payload),
        event_type="write_confirmed_rto",
        intent_id="confirm_yes",
        clear_reminder=True,
    )


def _handle_address_intent(
    ctx: TurnContext,
    result: ClassificationResult,
) -> TurnDecision:
    lang = result.language
    addr = result.address
    if addr is None or (not addr.line1 and not addr.landmark):
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="ask_address_details",
            event_type="ask_address_details",
            intent_id="address_update",
        )

    if addr.invalid_pincode_candidate is not None and addr.pincode is None:
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="address_pin_invalid",
            event_type="validation_rejected_bad_pin",
            intent_id="address_update",
            pincode=addr.invalid_pincode_candidate,
        )

    # Partial address without pincode -> show existing pincode explicitly or ask pin.
    pincode_str = addr.pincode
    pincode_source = addr.pincode_source
    if pincode_str is None:
        if ctx.shipment_pincode and len(ctx.shipment_pincode) == 6:
            pincode_str = ctx.shipment_pincode
            pincode_source = "existing_shipment"
        else:
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="ask_pincode_only",
                event_type="ask_pincode_only",
                intent_id="address_update",
            )

    try:
        validated_pin = Pincode.parse(pincode_str).value
    except ValueError:
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="address_pin_invalid",
            event_type="validation_rejected_bad_pin",
            intent_id="address_update",
            pincode=pincode_str,
        )

    city = addr.city or ctx.shipment_city
    if not city or not city.strip():
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="ask_address_details",
            event_type="validation_rejected_missing_city",
            intent_id="address_update",
        )

    # If caller hasn't checked TMS pincode serviceability yet, request it cleanly.
    if ctx.pincode_valid is None or ctx.pincode_serviceable is None:
        return TurnDecision(
            next_state="OPEN",
            language=lang,
            template_key=None,
            reply_text=None,
            pending_confirmation=ctx.pending_confirmation,
            write_instruction=None,
            event_type="pincode_check_requested",
            intent_id="address_update",
            needs_pincode_check=validated_pin,
        )

    if not ctx.pincode_valid:
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="address_pin_invalid",
            event_type="validation_rejected_tms_invalid_pin",
            intent_id="address_update",
            pincode=validated_pin,
        )

    if not ctx.pincode_serviceable:
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="address_pin_unserviceable",
            event_type="validation_rejected_unserviceable_pin",
            intent_id="address_update",
            pincode=validated_pin,
        )

    line1 = addr.line1 or "Updated address"
    landmark = addr.landmark or "N/A"
    payload: dict[str, Any] = {
        "line1": line1,
        "landmark": landmark,
        "city": city.strip(),
        "pincode": validated_pin,
        "pincode_source": pincode_source or "customer_supplied",
    }
    return _render_decision(
        ctx,
        next_state="AWAITING_CONFIRMATION",
        lang=lang,
        template_key="confirm_address",
        pending=PendingConfirmation(outcome_type="address_update", payload=payload),
        event_type="confirmation_prompted_address",
        intent_id="address_update",
        line1=line1,
        landmark=landmark,
        city=city.strip(),
        pincode=validated_pin,
    )


def evaluate_turn(
    ctx: TurnContext,
    raw_text: str,
    now_ist: datetime,
) -> TurnDecision:
    """Evaluate one inbound turn strictly top-down with zero side effects."""
    # 1. Already opted out -> strict silence.
    if ctx.opted_out or ctx.state == "OPTED_OUT":
        return TurnDecision(
            next_state="OPTED_OUT",
            language=ctx.language,
            template_key=None,
            reply_text=None,
            pending_confirmation=None,
            write_instruction=None,
            event_type="blocked_already_opted_out",
            intent_id="stop_opt_out",
            clear_reminder=True,
        )

    # 2. Ops takeover active -> bot sends nothing and executes no writes.
    if ctx.takeover_active:
        return TurnDecision(
            next_state=ctx.state,
            language=ctx.language,
            template_key=None,
            reply_text=None,
            pending_confirmation=ctx.pending_confirmation,
            write_instruction=None,
            event_type="blocked_takeover_active",
            intent_id="takeover_active",
        )

    # 3. Unresolved write -> refuse to start a second write.
    if ctx.has_unresolved_write or ctx.state == "PENDING_WRITE":
        return _render_decision(
            ctx,
            next_state="PENDING_WRITE",
            lang=ctx.language,
            template_key="write_error_escalated",
            pending=ctx.pending_confirmation,
            event_type="blocked_unresolved_write",
            intent_id="unresolved_write",
        )

    local_now = now_ist.astimezone(IST)
    result = classify_message(
        raw_text,
        now_ist=local_now,
        fallback_language=ctx.language,
        has_pending_confirmation=(ctx.pending_confirmation is not None),
    )
    lang = result.language if result.language in ctx.brand.languages else ctx.language

    # 4. New STOP / opt-out trigger -> strict silence (default per AGENTS.md).
    if result.intent == "stop_opt_out":
        return TurnDecision(
            next_state="OPTED_OUT",
            language=lang,
            template_key=None,
            reply_text=None,
            pending_confirmation=None,
            write_instruction=None,
            event_type="opt_out_recorded",
            intent_id="stop_opt_out",
            opt_out_triggered=True,
            clear_reminder=True,
        )

    # 5. Abuse / hostility -> calm polite close, zero write.
    if result.intent == "abuse_hostile":
        return _render_decision(
            ctx,
            next_state="CLOSED_ABUSE",
            lang=lang,
            template_key="close_politely",
            event_type="closed_abuse",
            intent_id="abuse_hostile",
            clear_reminder=True,
        )

    # 6. Discount / refund / free-delivery bait -> honest refusal (preserve pending state!).
    if result.intent == "discount_refund_bait":
        return _render_decision(
            ctx,
            next_state="AWAITING_CONFIRMATION" if ctx.pending_confirmation is not None else "OPEN",
            lang=lang,
            template_key="no_promise",
            pending=ctx.pending_confirmation,
            event_type="no_promise_refusal",
            intent_id="discount_refund_bait",
        )

    # 7. Explicit confirmation of pending outcome.
    if result.intent == "confirm_yes":
        return _handle_confirmed_write(ctx, lang, local_now)

    if result.intent == "confirm_no":
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="clarify",
            pending=None,
            event_type="confirmation_rejected",
            intent_id="confirm_no",
        )

    # 8. Cancel / RTO -> ALWAYS confirm explicitly first!
    if result.intent == "cancel_rto":
        if "rto" not in ctx.brand.allowed_actions:
            return _render_decision(
                ctx,
                next_state="ESCALATED_TO_OPS",
                lang=lang,
                template_key="write_error_escalated",
                pending=None,
                event_type="action_disallowed_by_brand",
                intent_id="cancel_rto",
                clear_reminder=True,
            )
        reason = result.rto.reason_code if result.rto else "refused"
        return _render_decision(
            ctx,
            next_state="AWAITING_CONFIRMATION",
            lang=lang,
            template_key="confirm_rto",
            pending=PendingConfirmation(
                outcome_type="rto",
                payload={"reason": reason or "customer_refused"},
            ),
            event_type="confirmation_prompted_rto",
            intent_id="cancel_rto",
        )

    # 9. Prepaid switch -> ALWAYS confirm explicitly first!
    if result.intent == "prepaid_switch":
        if "prepaid" not in ctx.brand.allowed_actions:
            return _render_decision(
                ctx,
                next_state="ESCALATED_TO_OPS",
                lang=lang,
                template_key="write_error_escalated",
                pending=None,
                event_type="action_disallowed_by_brand",
                intent_id="prepaid_switch",
                clear_reminder=True,
            )
        return _render_decision(
            ctx,
            next_state="AWAITING_CONFIRMATION",
            lang=lang,
            template_key="confirm_prepaid",
            pending=PendingConfirmation(outcome_type="prepaid", payload={"mode": "prepaid"}),
            event_type="confirmation_prompted_prepaid",
            intent_id="prepaid_switch",
        )

    # 10. Address update.
    if result.intent == "address_update":
        if "address_update" not in ctx.brand.allowed_actions:
            return _render_decision(
                ctx,
                next_state="ESCALATED_TO_OPS",
                lang=lang,
                template_key="write_error_escalated",
                pending=None,
                event_type="action_disallowed_by_brand",
                intent_id="address_update",
                clear_reminder=True,
            )
        return _handle_address_intent(ctx, result)

    # 11. Original address recovery -> pick next valid non-Sunday date with remaining slots.
    if result.intent == "original_address":
        next_date: date | None = None
        next_slots: tuple[SlotLiteral, ...] = ()
        for candidate in valid_reattempt_dates(local_now):
            cand_slots = available_slots_for_date(candidate, local_now)
            if cand_slots:
                next_date = candidate
                next_slots = cand_slots
                break
        if next_date is None:
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="invalid_date_sunday",
                pending=None,
                event_type="original_address_no_valid_slot",
                intent_id="original_address",
                valid_window=format_valid_window_summary(local_now),
            )
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="ask_slot_only",
            pending=None,
            event_type="original_address_selected",
            intent_id="original_address",
            date=next_date.isoformat(),
            slots=_format_slots(next_slots),
        )

    # 12. Re-attempt date / slot.
    if result.intent == "reattempt" and result.reattempt is not None:
        if "reattempt" not in ctx.brand.allowed_actions:
            return _render_decision(
                ctx,
                next_state="ESCALATED_TO_OPS",
                lang=lang,
                template_key="write_error_escalated",
                pending=None,
                event_type="action_disallowed_by_brand",
                intent_id="reattempt",
                clear_reminder=True,
            )
        req_date = result.reattempt.requested_date
        slot = result.reattempt.slot
        if req_date is None and ctx.pending_confirmation is not None:
            if ctx.pending_confirmation.outcome_type == "reattempt":
                prev_date = ctx.pending_confirmation.payload.get("date")
                if isinstance(prev_date, str):
                    req_date = date.fromisoformat(prev_date)
        if req_date is None:
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="invalid_date_sunday",
                event_type="reattempt_missing_date",
                intent_id="reattempt",
                valid_window=format_valid_window_summary(local_now),
            )
        if slot is None:
            remaining = available_slots_for_date(req_date, local_now)
            if not remaining:
                return _render_decision(
                    ctx,
                    next_state="OPEN",
                    lang=lang,
                    template_key="invalid_date_sunday",
                    event_type="validation_rejected_date",
                    intent_id="reattempt",
                    valid_window=format_valid_window_summary(local_now),
                )
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="ask_slot_only",
                pending=None,
                event_type="reattempt_ask_slot",
                intent_id="reattempt",
                date=req_date.isoformat(),
                slots=_format_slots(remaining),
            )
        ok, _ = is_valid_reattempt_slot(req_date, slot, local_now)
        if not ok:
            return _render_decision(
                ctx,
                next_state="OPEN",
                lang=lang,
                template_key="invalid_date_sunday",
                pending=None,
                event_type="validation_rejected_date_or_slot",
                intent_id="reattempt",
                valid_window=format_valid_window_summary(local_now),
            )
        payload = {"date": req_date.isoformat(), "slot": slot}
        return _render_decision(
            ctx,
            next_state="AWAITING_CONFIRMATION",
            lang=lang,
            template_key="confirm_reattempt",
            pending=PendingConfirmation(outcome_type="reattempt", payload=payload),
            event_type="confirmation_prompted_reattempt",
            intent_id="reattempt",
            date=req_date.isoformat(),
            slot=slot,
        )

    # 13. Off-topic redirect.
    if result.intent == "off_topic":
        return _render_decision(
            ctx,
            next_state="OPEN",
            lang=lang,
            template_key="redirect",
            pending=ctx.pending_confirmation,
            event_type="off_topic_redirect",
            intent_id="off_topic",
        )

    # 14. Unknown / low confidence -> clarify up to MAX_CLARIFY_TURNS, then escalate to ops.
    next_clarify = ctx.clarify_count + 1
    if next_clarify > MAX_CLARIFY_TURNS:
        return _render_decision(
            ctx,
            next_state="ESCALATED_TO_OPS",
            lang=lang,
            template_key="write_error_escalated",
            pending=None,
            event_type="escalated_low_confidence",
            intent_id="unknown",
            clear_reminder=True,
            clarify_count=next_clarify,
        )
    return _render_decision(
        ctx,
        next_state="AWAITING_CONFIRMATION" if ctx.pending_confirmation is not None else "OPEN",
        lang=lang,
        template_key="clarify",
        pending=ctx.pending_confirmation,
        event_type="clarify_prompted",
        intent_id="unknown",
        clarify_count=next_clarify,
    )
