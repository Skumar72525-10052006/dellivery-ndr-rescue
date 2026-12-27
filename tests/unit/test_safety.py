"""Unit tests for safety gates, PII redaction, IndianPhone, and G2 config (TC-14..TC-18)."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet

from ndr_rescue.adapters.crypto import FieldCipher
from ndr_rescue.adapters.logging import build_log_record, redact_text
from ndr_rescue.config.brand_loader import load_brand_configs
from ndr_rescue.config.settings import Settings
from ndr_rescue.domain.intent import classify_message
from ndr_rescue.domain.models import BrandConfig, IndianPhone, Pincode
from ndr_rescue.domain.safety import (
    contains_forbidden_promise,
    is_abuse_hostile,
    is_discount_refund_bait,
    is_opt_out_trigger,
)
from ndr_rescue.domain.templates import TEMPLATES

IST_REF = datetime(2026, 12, 28, 5, 0, tzinfo=UTC)  # 10:30 IST Monday


@pytest.mark.parametrize(
    ("raw", "expected_10"),
    [
        ("9167021521", "9167021521"),  # 10-digit starting with 91 MUST stay 10 digits!
        ("+91 91670 21521", "9167021521"),  # 12-digit with +91 -> strip 91
        ("919167021521", "9167021521"),  # 12-digit raw -> strip 91
        ("09167021521", "9167021521"),  # 11-digit leading 0 -> strip 0
        ("९१६७०२१५२१", "9167021521"),  # Devanagari digits
        ("௯௧௬௭௦௨௧௫௨௧", "9167021521"),  # Tamil digits
    ],
)
def test_tc16_indian_phone_normalization(raw: str, expected_10: str) -> None:
    phone = IndianPhone.parse(raw)
    assert phone.digits_10 == expected_10
    assert phone.e164 == f"+91{expected_10}"
    assert phone.masked == f"XXXXXX{expected_10[-4:]}"


@pytest.mark.parametrize("bad_raw", ["916702152", "9191670215210", "5167021521", ""])
def test_tc16_indian_phone_rejects_invalid(bad_raw: str) -> None:
    with pytest.raises(ValueError):
        IndianPhone.parse(bad_raw)


def test_tc09_pincode_unicode_digits() -> None:
    assert Pincode.parse("५६००३८").value == "560038"
    assert Pincode.parse("௫௬௦௦௩௮").value == "560038"
    with pytest.raises(ValueError):
        Pincode.parse("41102")
    with pytest.raises(ValueError):
        Pincode.parse("011001")


@pytest.mark.parametrize(
    "msg",
    [
        "STOP",
        "stop",
        "UNSUBSCRIBE",
        "please stop messaging me",
        "message mat bhejo",
        "stop bhejna band karo",
        "idiot scammer stop bhejna band karo",  # STOP inside abuse!
        "मैसेज मत भेजो",
        "मैसेज बंद करो",
        "மெசேஜ் நிறுத்து",
        "தகவல் அனுப்ப வேண்டாம்",
    ],
)
def test_tc17_opt_out_beats_abuse_and_handles_multilingual(msg: str) -> None:
    assert is_opt_out_trigger(msg) is True
    res = classify_message(msg, now_ist=IST_REF)
    assert res.intent == "stop_opt_out"
    assert res.confidence == 1.0


@pytest.mark.parametrize(
    "msg",
    [
        "don't stop delivery please",
        "stop mat karo",
        "रोको मत",
        "நிறுத்த வேண்டாம்",
        "stop wasting my time",
    ],
)
def test_tc17_opt_out_respects_negations_and_frustration(msg: str) -> None:
    assert is_opt_out_trigger(msg) is False


def test_tc14_abuse_and_no_promise_bait_and_template_audit() -> None:
    assert is_abuse_hostile("stop wasting my time you scammers") is True
    assert is_discount_refund_bait("give 10% off or ₹50 off") is True
    assert is_discount_refund_bait("money back please") is True
    assert is_discount_refund_bait("मुझे छूट चाहिए") is True
    assert is_discount_refund_bait("தள்ளுபடி வேண்டும்") is True

    # Compound bait + slot: no_promise wins safely!
    comp = classify_message("give discount or deliver tomorrow evening", now_ist=IST_REF)
    assert comp.intent == "discount_refund_bait"

    # Outbound audit: ALL 100 approved templates must contain ZERO forbidden promises!
    for lang, catalog in TEMPLATES.items():
        for key, text in catalog.items():
            assert contains_forbidden_promise(text) is False, f"{lang}.{key} failed promise check"

    # Affirmative promise MUST be caught by audit helper.
    assert contains_forbidden_promise("We will give you a 10% discount today.") is True

    # Regression: mixed refusal + affirmative promise MUST still be rejected!
    assert (
        contains_forbidden_promise(
            "I cannot offer free delivery, but we will give you a 10% discount today."
        )
        is True
    )


def test_tc15_crypto_rotation_and_unicode_log_redaction() -> None:
    k1 = Fernet.generate_key().decode("ascii")
    k2 = Fernet.generate_key().decode("ascii")
    pepper = "synth_test_pepper_32_bytes_long!"

    old_cipher = FieldCipher([k1], pepper)
    ct = old_cipher.encrypt_text("9167021521")
    assert b"9167021521" not in ct

    # Rotating to [k2, k1] decrypts k1 rows cleanly and encrypts new rows with k2.
    rotated = FieldCipher([k2, k1], pepper)
    assert rotated.decrypt_text(ct) == "9167021521"
    assert rotated.hash_phone("+91 91670 21521") == old_cipher.hash_phone("9167021521")

    # Log redaction scrubs phones (ASCII + Devanagari), secrets, bearer tokens, pincodes.
    raw = (
        "Bearer supersecrettoken123 tms_api_key=live_abc tms_rawkey123456 "
        "phone 9167021521 and ९१६७०२१५२१ pin 560038 awb DLV123456"
    )
    scrubbed = redact_text(raw)
    assert "supersecrettoken123" not in scrubbed
    assert "live_abc" not in scrubbed
    assert "tms_rawkey123456" not in scrubbed
    assert "9167021521" not in scrubbed
    assert "560038" not in scrubbed
    assert "DLV123456" in scrubbed  # alphanumeric AWB MUST NOT be mangled as pincode!

    # Allowlisted JSON drops raw text fields completely.
    record = json.loads(
        build_log_record(
            "INFO",
            "turn_done",
            awb="AWB1",
            latency_ms=4,
            body="secret customer address 123",
            customer_name="Hidden Name",
        )
    )
    assert "body" not in record
    assert "customer_name" not in record
    assert record["awb"] == "AWB1"


def test_tc18_brand_config_rejects_safety_override_and_llm_blocked() -> None:
    registry = load_brand_configs()
    assert "default" in registry

    with pytest.raises(ValueError, match="forbidden_brand_config_keys"):
        BrandConfig.from_dict(
            {
                "brand_id": "bad_brand",
                "display_name": "Bad",
                "allow_opt_out_bypass": True,
            }
        )

    with pytest.raises(ValueError, match="LLM_ENABLED=true"):
        Settings(llm_enabled=True)

    with pytest.raises(ValueError, match="Missing required production secrets"):
        Settings(app_env="production")
