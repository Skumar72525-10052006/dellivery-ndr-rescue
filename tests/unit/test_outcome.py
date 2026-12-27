"""Unit tests for 25x4 template parity, locale checks, and FSM transitions."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from ndr_rescue.domain.clock import IST
from ndr_rescue.domain.models import BrandConfig, PendingConfirmation
from ndr_rescue.domain.state_machine import TurnContext, evaluate_turn
from ndr_rescue.domain.templates import TEMPLATES, render_template, verify_template_parity

MON_MORNING_IST = datetime(2026, 12, 28, 10, 0, tzinfo=IST)
BRAND = BrandConfig(brand_id="default", display_name="DemoBrand")


def _base_ctx(**overrides: object) -> TurnContext:
    kwargs: dict[str, object] = {
        "awb": "AWB101",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "cod_amount_inr": Decimal("599"),
        "shipment_city": "Bengaluru",
        "shipment_pincode": "560038",
        "state": "OPEN",
        "language": "en",
        "opted_out": False,
        "takeover_active": False,
        "has_unresolved_write": False,
        "pending_confirmation": None,
        "brand": BRAND,
    }
    kwargs.update(overrides)
    return TurnContext(**kwargs)  # type: ignore[arg-type]


def test_template_25x4_parity_and_locale_checks() -> None:
    assert verify_template_parity() == []
    assert len(TEMPLATES["en"]) == 25
    assert len(TEMPLATES["hinglish"]) == 25
    assert len(TEMPLATES["hi"]) == 25
    assert len(TEMPLATES["ta"]) == 25

    # Neutral tone replaces "Hi, " with "Hello, " only on English openers.
    text, used = render_template(
        "opener_not_reachable",
        "en",
        tone="neutral_direct",
        brand="DemoBrand",
        awb="AWB1",
        cod_amount="100",
        slots="morning / evening",
    )
    assert used == "en"
    assert text.startswith("Hello, ")

    # UTF-8 round-trip preserves Devanagari & Tamil combining marks unchanged.
    for lang in ("hi", "ta"):
        sample = TEMPLATES[lang]["write_done_reattempt"]
        assert sample.encode("utf-8").decode("utf-8") == sample


def test_fsm_confirm_before_write_for_rto_and_reattempt() -> None:
    # Turn 1 refusal -> asks confirm_rto, ZERO write!
    d1 = evaluate_turn(_base_ctx(), "I never ordered this, cancel it", MON_MORNING_IST)
    assert d1.next_state == "AWAITING_CONFIRMATION"
    assert d1.template_key == "confirm_rto"
    assert d1.write_instruction is None

    # Turn 2 "Yes" -> emits write instruction!
    d2 = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=d1.pending_confirmation),
        "Yes",
        MON_MORNING_IST,
    )
    assert d2.next_state == "PENDING_WRITE"
    assert d2.write_instruction is not None
    assert d2.write_instruction.outcome_type == "rto"

    # Re-attempt happy path: tomorrow evening -> confirm -> Yes -> write!
    r1 = evaluate_turn(_base_ctx(), "deliver tomorrow evening", MON_MORNING_IST)
    assert r1.next_state == "AWAITING_CONFIRMATION"
    assert r1.template_key == "confirm_reattempt"
    assert r1.write_instruction is None

    r2 = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=r1.pending_confirmation),
        "yes",
        MON_MORNING_IST,
    )
    assert r2.write_instruction is not None
    assert r2.write_instruction.outcome_type == "reattempt"
    assert r2.write_instruction.payload == {"date": "2026-12-29", "slot": "evening"}


def test_fsm_expired_slot_revalidated_at_write_time() -> None:
    # Customer confirmed morning slot earlier; now it is 13:00 IST same day -> MUST reject!
    pending = PendingConfirmation(
        outcome_type="reattempt",
        payload={"date": "2026-12-28", "slot": "morning"},
    )
    afternoon_ist = datetime(2026, 12, 28, 13, 0, tzinfo=IST)
    dec = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=pending),
        "yes",
        afternoon_ist,
    )
    assert dec.write_instruction is None
    assert dec.template_key == "ask_slot_only"


def test_fsm_address_pincode_check_and_partial_pin_explicit() -> None:
    # First pass requests TMS pincode serviceability check (never skips TMS-Q4!).
    d1 = evaluate_turn(_base_ctx(), "Flat 12, MG Road, Bengaluru 560038", MON_MORNING_IST)
    assert d1.needs_pincode_check == "560038"
    assert d1.write_instruction is None

    # Unserviceable pincode rejects cleanly.
    d_unserv = evaluate_turn(
        _base_ctx(pincode_valid=True, pincode_serviceable=False),
        "Flat 12, MG Road, Bengaluru 999999",
        MON_MORNING_IST,
    )
    assert d_unserv.template_key == "address_pin_unserviceable"
    assert d_unserv.write_instruction is None

    # Partial address without pin shows existing shipment pincode EXPLICITLY in confirmation!
    d_partial = evaluate_turn(
        _base_ctx(pincode_valid=True, pincode_serviceable=True),
        "Flat 99, near Park, Bengaluru",
        MON_MORNING_IST,
    )
    assert d_partial.template_key == "confirm_address"
    assert d_partial.reply_text is not None and "560038" in d_partial.reply_text
    assert d_partial.pending_confirmation is not None
    assert d_partial.pending_confirmation.payload["pincode_source"] == "existing_shipment"


def test_fsm_safety_gates_stop_takeover_and_clarify_escalation() -> None:
    # STOP triggers strict silence and clears reminder.
    d_stop = evaluate_turn(_base_ctx(), "stop bhejna band karo", MON_MORNING_IST)
    assert d_stop.next_state == "OPTED_OUT"
    assert d_stop.reply_text is None
    assert d_stop.opt_out_triggered is True
    assert d_stop.clear_reminder is True

    # Ops takeover pauses bot completely.
    d_take = evaluate_turn(_base_ctx(takeover_active=True), "deliver tomorrow", MON_MORNING_IST)
    assert d_take.reply_text is None
    assert d_take.write_instruction is None

    # 3rd consecutive unclear message escalates cleanly to ops.
    d_esc = evaluate_turn(_base_ctx(clarify_count=2), "asdfghjkl", MON_MORNING_IST)
    assert d_esc.next_state == "ESCALATED_TO_OPS"
    assert d_esc.template_key == "write_error_escalated"


def test_fsm_regressions_original_address_bait_brand_and_bare_pin() -> None:
    import pytest

    from ndr_rescue.domain.templates import city_fallback_language

    # Regression 1: original_address on SUNDAY MUST NOT prompt Sunday date!
    sunday_ist = datetime(2026, 12, 27, 10, 0, tzinfo=IST)
    d_orig_sun = evaluate_turn(_base_ctx(), "original address", sunday_ist)
    assert d_orig_sun.reply_text is not None
    assert "2026-12-27" not in d_orig_sun.reply_text
    assert "2026-12-28" in d_orig_sun.reply_text

    # Regression 2: original_address on weekday night (>20:00 IST) rolls to next day.
    mon_night = datetime(2026, 12, 28, 21, 0, tzinfo=IST)
    d_orig_night = evaluate_turn(_base_ctx(), "original address", mon_night)
    assert d_orig_night.reply_text is not None
    assert "2026-12-29" in d_orig_night.reply_text

    # Regression 3: discount_refund_bait during AWAITING_CONFIRMATION preserves state!
    pending = PendingConfirmation(
        outcome_type="reattempt",
        payload={"date": "2026-12-29", "slot": "morning"},
    )
    d_bait = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=pending),
        "give 10% discount please",
        MON_MORNING_IST,
    )
    assert d_bait.next_state == "AWAITING_CONFIRMATION"
    assert d_bait.pending_confirmation == pending
    assert d_bait.template_key == "no_promise"

    # Regression 4: BrandConfig.allowed_actions enforced for disallowed actions!
    restricted_brand = BrandConfig(
        brand_id="reattempt_only",
        display_name="StrictBrand",
        allowed_actions=("reattempt",),
    )
    d_prepaid_blocked = evaluate_turn(
        _base_ctx(brand=restricted_brand), "pay online prepaid", MON_MORNING_IST
    )
    assert d_prepaid_blocked.next_state == "ESCALATED_TO_OPS"
    assert d_prepaid_blocked.event_type == "action_disallowed_by_brand"
    assert d_prepaid_blocked.write_instruction is None

    # Regression 5: bare 6-digit pincode without street line asks full address (never invents).
    d_bare_pin = evaluate_turn(
        _base_ctx(pincode_valid=True, pincode_serviceable=True),
        "560038",
        MON_MORNING_IST,
    )
    assert d_bare_pin.template_key == "ask_address_details"
    assert d_bare_pin.write_instruction is None

    # Additional template & FSM branch coverage (missing placeholder, fallback lang, confirm_no).
    assert city_fallback_language("Chennai", ("en", "hi")) == "en"
    assert city_fallback_language("UnknownCity", ("hi",)) == "hi"
    with pytest.raises(KeyError):
        render_template("nonexistent_key", "en")
    with pytest.raises(ValueError, match="Missing template placeholders"):
        render_template("confirm_reattempt", "en", awb="AWB1")

    d_no = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=pending),
        "no",
        MON_MORNING_IST,
    )
    assert d_no.next_state == "OPEN"
    assert d_no.pending_confirmation is None

    d_unres = evaluate_turn(
        _base_ctx(has_unresolved_write=True), "tomorrow morning", MON_MORNING_IST
    )
    assert d_unres.next_state == "PENDING_WRITE"
    assert d_unres.event_type == "blocked_unresolved_write"

    d_red = evaluate_turn(_base_ctx(), "what is the weather today", MON_MORNING_IST)
    assert d_red.template_key == "redirect"

    # Extra disallowed BrandConfig actions + clock summary coverage.
    from ndr_rescue.domain.clock import format_valid_window_summary

    assert "2026-12-28" in format_valid_window_summary(MON_MORNING_IST)
    assert (
        evaluate_turn(
            _base_ctx(brand=restricted_brand),
            "Flat 12, MG Road, Bengaluru 560038",
            MON_MORNING_IST,
        ).event_type
        == "action_disallowed_by_brand"
    )
    assert (
        evaluate_turn(
            _base_ctx(brand=restricted_brand),
            "cancel order",
            MON_MORNING_IST,
        ).event_type
        == "action_disallowed_by_brand"
    )
    rto_only = BrandConfig(
        brand_id="rto_only",
        display_name="RtoOnly",
        allowed_actions=("rto",),
    )
    assert (
        evaluate_turn(
            _base_ctx(brand=rto_only),
            "tomorrow morning",
            MON_MORNING_IST,
        ).event_type
        == "action_disallowed_by_brand"
    )
    assert (
        evaluate_turn(
            _base_ctx(
                brand=rto_only,
                state="AWAITING_CONFIRMATION",
                pending_confirmation=pending,
            ),
            "yes",
            MON_MORNING_IST,
        ).event_type
        == "action_disallowed_by_brand"
    )

    # Sunday & missing-date & prepaid/address confirm_yes branches.
    assert (
        evaluate_turn(_base_ctx(), "deliver 2026-12-27 morning", MON_MORNING_IST).template_key
        == "invalid_date_sunday"
    )
    assert (
        evaluate_turn(_base_ctx(), "morning", MON_MORNING_IST).template_key
        == "invalid_date_sunday"
    )
    pre_pend = PendingConfirmation(outcome_type="prepaid", payload={"mode": "prepaid"})
    pre_w = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=pre_pend),
        "yes",
        MON_MORNING_IST,
    )
    assert pre_w.write_instruction is not None and pre_w.write_instruction.outcome_type == "prepaid"
    addr_pend = PendingConfirmation(
        outcome_type="address_update",
        payload={"line1": "12 MG Rd", "landmark": "Metro", "city": "Pune", "pincode": "411001"},
    )
    addr_w = evaluate_turn(
        _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=addr_pend),
        "yes",
        MON_MORNING_IST,
    )
    assert addr_w.write_instruction is not None
    assert addr_w.write_instruction.outcome_type == "address_update"
    bad_addr_pend = PendingConfirmation(
        outcome_type="address_update",
        payload={"line1": "12 MG Rd", "landmark": "Metro", "city": "", "pincode": "411001"},
    )
    assert (
        evaluate_turn(
            _base_ctx(state="AWAITING_CONFIRMATION", pending_confirmation=bad_addr_pend),
            "yes",
            MON_MORNING_IST,
        ).template_key
        == "ask_address_details"
    )
    assert (
        evaluate_turn(_base_ctx(opted_out=True), "hello", MON_MORNING_IST).reply_text is None
    )
    assert (
        evaluate_turn(
            _base_ctx(pincode_valid=False, pincode_serviceable=False),
            "Flat 12, MG Road, Bengaluru 560038",
            MON_MORNING_IST,
        ).template_key
        == "address_pin_invalid"
    )
    assert (
        evaluate_turn(
            _base_ctx(shipment_pincode=""),
            "Flat 12, MG Road, Bengaluru",
            MON_MORNING_IST,
        ).template_key
        == "ask_pincode_only"
    )
