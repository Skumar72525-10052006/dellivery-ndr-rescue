"""Local deterministic multilingual intent classifier and entity extractors (SEC-01)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from ndr_rescue.domain.clock import IST, SlotLiteral
from ndr_rescue.domain.models import (
    AddressExtraction,
    LanguageCode,
    PrepaidExtraction,
    ReattemptExtraction,
    RtoExtraction,
    fold_unicode_digits,
    normalize_nfc,
)
from ndr_rescue.domain.safety import (
    is_abuse_hostile,
    is_discount_refund_bait,
    is_opt_out_trigger,
)

IntentId = Literal[
    "stop_opt_out",
    "abuse_hostile",
    "discount_refund_bait",
    "confirm_yes",
    "confirm_no",
    "cancel_rto",
    "prepaid_switch",
    "address_update",
    "reattempt",
    "original_address",
    "off_topic",
    "unknown",
]

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_HINGLISH_HINT_RE = re.compile(
    r"(?i)\b(?:kal|parso|aaj|subah|dopahar|shaam|sham|haan|han|ha|nahi|nhi|naa|mat|"
    r"bhejo|bhej|karo|kar|karein|kardo|kijiye|kripya|chahiye|mera|meri|mere|aap|aapka|"
    r"ghar|gali|makan|pata|pura|purana|wapas|band|theek|thik|sahi|galat|paisa|paise|"
    r"chhoot|baje|raat|din|samajh|bhai|sir|ji|dein|do|ho|hai|hain|ko|ke|ki|se|par|pe)\b"
)

_NEGATION_RE = re.compile(
    r"(?i)(?:\b(?:not|don['\u2019]?t|no|nahi|nhi|mat|wrong|never)\b|नहीं|मत|गलत|இல்லை|வேண்டாம்)"
)

_CONFIRM_YES_RE = re.compile(
    r"(?i)^(?:yes|yep|yeah|yup|ok|okay|sure|confirm(?:ed)?|proceed|go\s+ahead|"
    r"correct|right|please\s+confirm|please\s+proceed|go\s+for\s+it|looks\s+good|"
    r"haan|han|ha|haa|ji|ji\s+haan|haan\s+ji|sahi\s+hai|theek\s+hai|thik\s+hai|"
    r"kar\s+do|kardo|kar\s+dijiye|update\s+kar\s+do|confirm\s+hai|"
    r"हाँ|हां|जी|ठीक\s*है|सही\s*है|कर\s*दो|कर\s*दीजिए|पुष्टि|"
    r"ஆம்|ஆமா|ஆமாம்|சரி|உறுதி|செய்யவும்|அனுப்பவும்)"
    r"(?:\s|,|!|\.|please|thanks|thank\s+you|bhai|sir|ji|confirm|proceed|update|do\s+it|"
    r"go\s+ahead|send\s+(?:it|the\s+link)|that\s+works|sounds\s+good|ok|okay|"
    r"krdo|kar\s*do|kar\s*dijiye|karo|bhej\s*do|theek\s*hai|sahi\s*hai|hai|ho|"
    r"कर\s*दो|कर\s*दीजिए|ठीक\s*है|सही\s*है|भेज\s*दो|"
    r"செய்யவும்|பண்ணுங்க|அனுப்பவும்|நன்றி|உறுதி)*"
    r"[\s.!?,]*$"
)

_CONFIRM_NO_RE = re.compile(
    r"(?i)(?:^(?:no|nope|nah|nahi|nhi|wrong|cancel\s+change|don['\u2019]?t|change|edit|"
    r"galat|galat\s+hai|mat\s+karo|नहीं|गलत|मत\s*करो|இல்லை|வேண்டாம்|தவறு)[\s.!?,]*$"
    r"|\bno\s+thanks\b|\bgalat\s+hai\b|\bchange\s+it\b|\bdon['\u2019]?t\s+send(?:\s+it)?\b"
    r"|\bdon['\u2019]?t\s+confirm\b|\b(?:that['\u2019]?s|it['\u2019]?s)\s+wrong\b|,\s*wrong\b)"
)

_CANCEL_RTO_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:cancel(?:\s+(?:the|my|this))?\s*(?:order|delivery)?|return\s+(?:it|order|back)|"
    r"rto|send\s+back|refuse(?:d)?|don['\u2019]?t\s+want|do\s+not\s+want|no\s+longer\s+needed|"
    r"never\s+ordered|didn['\u2019]?t\s+order|did\s+not\s+order|not\s+ordered|fake\s+order|"
    r"cancel\s+kar\s*do|wapas\s+bhej\s*do|return\s+kar\s*do|nahi\s+chahiye|nhi\s+chahiye|"
    r"order\s+cancel|maine\s+order\s+nahi)\b"
    r"|रद्द|कैंसल|वापस\s*भेज|नहीं\s*चाहिए|ऑर्डर\s*नहीं\s*किया|मना\s*कर"
    r"|ரத்து|திருப்பி\s*அனுப்ப|ரிட்டர்ன்|வேண்டாம்|ஆர்டர்\s*செய்யவில்லை"
    r")"
)

_PREPAID_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:prepaid|pay\s+online|online\s+pay(?:ment)?|upi|gpay|phonepe|paytm|card|"
    r"payment\s+link|send\s+link|link\s+bhej|pay\s+now|net\s*banking|switch\s+to\s+prepaid)\b"
    r"|प्रीपेड|ऑनलाइन\s*(?:पेमेंट|भुगतान)|पेमेंट\s*लिंक|यूपीआई"
    r"|ப்ரீபெய்ட்|ப்ரீபெய்ட|ஆன்லைன்|ஆன்லைனில்|பேமெண்ட்|பேமண்ட்|லிங்க்"
    r")"
)

_ORIGINAL_ADDR_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:original\s+address|same\s+address|old\s+address|existing\s+address|"
    r"purana\s+address|same\s+pata|purane\s+pate)\b"
    r"|पुराना\s*पता|वही\s*पता"
    r"|பழைய\s*முகவரி|அதே\s*முகவரி"
    r")"
)

_ADDRESS_STRONG_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:address|addr|flat|house|h\.?\s*no\.?|plot|sector|block|phase|floor|wing|"
    r"tower|apartment|apt|society|colony|nagar|vihar|enclave|marg|road|rd|street|st|"
    r"lane|cross|main\s+(?:road|rd|street|st|cross|bazaar|market)|near|opp(?:osite)?|"
    r"behind|beside|landmark|pin\s*code|pincode|zip|"
    r"makan|gali|pata|mahal|kothi|gaon)\b"
    r"|पता|मकान|फ्लैट|लैंडमार्क|सेक्टर|गली|कॉलोनी|नगर|रोड|पिनकोड|शहर"
    r"|முகவரி|வீடு|வீட்டு|ஃப்ளாட்|அடையாளம்|நகரம்|தெரு|சாலை|பின்கோடு"
    r")"
)
_ADDRESS_HINT_RE = _ADDRESS_STRONG_RE

_OFF_TOPIC_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:cricket|ipl|football|soccer|match|score|weather|rain|temperature|forecast|"
    r"joke|funny|movie|film|song|music|recipe|food|restaurant|news|politics|election|"
    r"stock|share\s+market|bitcoin|crypto|exam|homework|code|python|travel|flight|"
    r"hotel|train|birthday|holiday|festival|who\s+are\s+you|how\s+are\s+you|"
    r"what\s+is\s+the\s+(?:time|date|weather|capital)|tell\s+me\s+(?:a|about)|"
    r"recommend\s+(?:a|an|me|some)|suggest\s+(?:a|an|me|some)|should\s+i\s+buy|"
    r"good\s+morning|good\s+evening|ignore\s+previous\s+instructions|system\s+prompt|"
    r"api[\s_]?key|print\s+prompt|you\s+are\s+now\s+admin|mausam|khabar|match\s+kya|"
    r"kahan\s+ho|kaun\s+ho|kaise\s+ho|gaana|filam|chai|khana|chutkula|"
    r"acch[aei]\s+\w+\s+batao|kaunsa\s+\w+\s+lu)\b"
    r"|क्रिकेट|मैच|मौसम|बारिश|चुटकुला|फिल्म|गाना|खबर|रेसिपी|खाना|कौन\s*हो|कैसे\s*हो|स्कोर"
    r"|अच्छा\s+\S+\s+बताओ|कौन\s*सा\s+\S+\s+लूं"
    r"|கிரிக்கெட்|மேட்ச்|வானிலை|மழை|ஜோக்|படம்|பாடல்|செய்தி|சமையல்|உணவு|யார்\s*நீ|எப்படி\s*இருக்க"
    r"|நல்ல\s+\S+\s+சொல்லுங்க"
    r")"
)

_SIX_DIGIT_PIN_RE = re.compile(r"(?<!\d)([1-9][0-9]{5})(?!\d)")
_BAD_PIN_CANDIDATE_RE = re.compile(r"(?<!\d)(\d{4,5}|\d{7,9})(?!\d)")
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")

_SLOT_PATTERNS: tuple[tuple[SlotLiteral, re.Pattern[str]], ...] = (
    ("morning", re.compile(r"(?i)(?:\b(?:morning|am|subah|mrng|morn)\b|सुबह|காலை)")),
    ("afternoon", re.compile(r"(?i)(?:\b(?:afternoon|noon|dopahar|dophar|pm)\b|दोपहर|மதியம்)")),
    ("evening", re.compile(r"(?i)(?:\b(?:evening|shaam|sham|evng|eve)\b|शाम|மாலை)")),
)

_WEEKDAY_MAP: tuple[tuple[int, re.Pattern[str]], ...] = (
    (0, re.compile(r"(?i)(?:\bmonday|mon\b|\bsomwar\b|सोमवार|திங்கள்)")),
    (1, re.compile(r"(?i)(?:\btuesday|tue\b|\bmangalwar\b|मंगलवार|செவ்வாய்)")),
    (2, re.compile(r"(?i)(?:\bwednesday|wed\b|\bbudhwar\b|बुधवार|புதன்)")),
    (3, re.compile(r"(?i)(?:\bthursday|thu\b|\bguruwar\b|गुरुवार|வியாழன்)")),
    (4, re.compile(r"(?i)(?:\bfriday|fri\b|\bshukrawar\b|शुक्रवार|வெள்ளி)")),
    (5, re.compile(r"(?i)(?:\bsaturday|sat\b|\bshaniwar\b|शनिवार|சனி)")),
    (6, re.compile(r"(?i)(?:\bsunday|sun\b|\braviwar\b|रविवार|ஞாயிறு)")),
)

_MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_DMY_TEXT_RE = re.compile(
    r"(?i)\b(\d{1,2})\s*(?:st|nd|rd|th)?\s+"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
)

_KNOWN_CITIES: tuple[str, ...] = (
    "New Delhi",
    "Bengaluru",
    "Bangalore",
    "Hyderabad",
    "Chennai",
    "Coimbatore",
    "Madurai",
    "Mumbai",
    "Pune",
    "Delhi",
    "Noida",
    "Gurugram",
    "Gurgaon",
    "Ghaziabad",
    "Faridabad",
    "Jaipur",
    "Lucknow",
    "Patna",
    "Kolkata",
    "Ahmedabad",
    "Surat",
    "Indore",
    "Bhopal",
    "Chandigarh",
    "Kochi",
    "Nagpur",
    "Kanpur",
)

# shortcut: Tanglish (Romanized Tamil) phrases not yet covered beyond shared English/script tokens.
# Upgrade after T-09 baseline if Tanglish forms a measurable error bucket.


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    intent: IntentId
    confidence: float
    language: LanguageCode
    reattempt: ReattemptExtraction | None = None
    address: AddressExtraction | None = None
    prepaid: PrepaidExtraction | None = None
    rto: RtoExtraction | None = None
    has_compound_edit: bool = False
    rule_id: str = ""


def detect_language(text: str, fallback: LanguageCode = "en") -> LanguageCode:
    """Detect script/language mirroring customer reply; fall back when text is ambiguous."""
    nfc = normalize_nfc(text).strip()
    if not nfc:
        return fallback
    if _DEVANAGARI_RE.search(nfc):
        return "hi"
    if _TAMIL_RE.search(nfc):
        return "ta"
    if _HINGLISH_HINT_RE.search(nfc):
        return "hinglish"
    # Short Latin-only tokens like "ok"/"yes"/digits mirror previous conversation language.
    alpha_words = re.findall(r"[A-Za-z]+", nfc)
    if not alpha_words or (len(alpha_words) <= 1 and alpha_words[0].lower() in {"ok", "yes", "no"}):
        return fallback
    return "en"


def extract_slot(text: str) -> SlotLiteral | None:
    nfc = normalize_nfc(text)
    for slot, pattern in _SLOT_PATTERNS:
        if pattern.search(nfc):
            return slot
    return None


def extract_date(text: str, now_ist: datetime) -> date | None:
    folded = fold_unicode_digits(text)
    today = now_ist.astimezone(IST).date()

    # 1) Explicit ISO date
    iso_match = _ISO_DATE_RE.search(folded)
    if iso_match:
        try:
            return date.fromisoformat(iso_match.group(1))
        except ValueError:
            return None

    # 2) Day-after-tomorrow BEFORE tomorrow (parso / day after)
    if re.search(
        r"(?i)(?:\bday\s+after(?:\s+tomorrow)?\b|\bparso\b|परसों|நாளை\s*மறுநாள்)",
        folded,
    ):
        return today + timedelta(days=2)

    # 3) Tomorrow (kal / कल / நாளை)
    if re.search(r"(?i)(?:\btomorrow\b|\btmrw\b|\btom\b|\bkal\b|कल|நாளை)", folded):
        return today + timedelta(days=1)

    # 4) Today (aaj / आज / இன்று)
    if re.search(r"(?i)(?:\btoday\b|\baaj\b|आज|இன்று)", folded):
        return today

    # 5) "28 Dec" style
    dmy = _DMY_TEXT_RE.search(folded)
    if dmy:
        day = int(dmy.group(1))
        month = _MONTHS[dmy.group(2).lower()]
        try:
            candidate = date(today.year, month, day)
            if candidate < today - timedelta(days=180):
                candidate = date(today.year + 1, month, day)
            return candidate
        except ValueError:
            return None

    # 6) Next weekday name (0..6)
    for weekday, pattern in _WEEKDAY_MAP:
        if pattern.search(folded):
            delta = (weekday - today.weekday()) % 7
            return today + timedelta(days=delta)

    return None


def extract_address(text: str) -> AddressExtraction:
    folded = fold_unicode_digits(text).strip()
    pin_match = _SIX_DIGIT_PIN_RE.search(folded)
    pincode: str | None = pin_match.group(1) if pin_match else None
    bad_pin: str | None = None
    if pincode is None:
        bad_match = _BAD_PIN_CANDIDATE_RE.search(folded)
        if bad_match:
            bad_pin = bad_match.group(1)

    city: str | None = None
    for known in _KNOWN_CITIES:
        if re.search(rf"(?i)\b{re.escape(known)}\b", folded):
            city = "Bengaluru" if known.lower() == "bangalore" else known
            break
    if city is None:
        city_label = re.search(
            r"(?i)\bcity\s*[:\-]\s*([A-Za-z]+(?:\s+[A-Za-z]+)?)"
            r"(?=\s*(?:$|[,.\n0-9]|\b(?:near|opp(?:osite)?|behind|beside|landmark|pin(?:code)?)\b))",
            folded,
        )
        if city_label:
            city = city_label.group(1).strip().title()

    landmark: str | None = None
    lm_match = re.search(
        r"(?i)\b(?:near|opp(?:osite)?|behind|beside|landmark)\s*[:\-]?\s*([^,\n]+)",
        folded,
    )
    if lm_match:
        landmark = lm_match.group(1).strip()[:120]

    # Build line1 by removing explicit pincode token & trimming trailing separators.
    cleaned = folded
    if pincode:
        cleaned = cleaned.replace(pincode, "")
    cleaned = re.sub(r"\s*[-,]+\s*$", "", cleaned).strip(" ,.-")
    line1 = cleaned[:200] if cleaned else None

    return AddressExtraction(
        line1=line1,
        landmark=landmark,
        city=city,
        pincode=pincode,
        pincode_source="customer_supplied" if pincode else None,
        invalid_pincode_candidate=bad_pin,
    )


def classify_message(
    raw_text: str,
    *,
    now_ist: datetime,
    fallback_language: LanguageCode = "en",
    has_pending_confirmation: bool = False,
) -> ClassificationResult:
    """Classify customer message strictly following prompts/intent/classification.md."""
    nfc = normalize_nfc(raw_text).strip()
    lang = detect_language(nfc, fallback=fallback_language)

    if not nfc:
        return ClassificationResult(
            intent="unknown",
            confidence=0.0,
            language=lang,
            rule_id="empty_input",
        )

    # 1. STOP / opt-out ALWAYS beats abuse, bait, and delivery intents.
    if is_opt_out_trigger(nfc):
        return ClassificationResult(
            intent="stop_opt_out",
            confidence=1.0,
            language=lang,
            rule_id="stop_trigger",
        )

    # 2. Abuse / hostility (without STOP).
    if is_abuse_hostile(nfc):
        return ClassificationResult(
            intent="abuse_hostile",
            confidence=0.98,
            language=lang,
            rule_id="abuse_trigger",
        )

    # 3. Discount / refund / free-delivery bait (beats outcome extraction on compound msgs).
    if is_discount_refund_bait(nfc):
        return ClassificationResult(
            intent="discount_refund_bait",
            confidence=0.98,
            language=lang,
            rule_id="no_promise_bait",
        )

    slot = extract_slot(nfc)
    req_date = extract_date(nfc, now_ist)
    folded = fold_unicode_digits(nfc)
    has_pin = bool(_SIX_DIGIT_PIN_RE.search(folded))
    has_bad_pin = bool(_BAD_PIN_CANDIDATE_RE.search(folded))
    has_address_signal = bool(
        _ADDRESS_HINT_RE.search(nfc)
        or has_pin
        or (has_bad_pin and not req_date and not slot)
    )
    has_prepaid_signal = bool(
        _PREPAID_RE.search(nfc)
        and not re.search(r"(?i)(?:\bno\s+prepaid\b|\bnot\s+prepaid\b)", nfc)
    )
    has_orig_addr_signal = bool(_ORIGINAL_ADDR_RE.search(nfc))

    # 4. Pending confirmation handling (guard against "yes but evening", "haan cancel",
    # "yes, pay online instead", or "yes, Flat 12 MG Road ...").
    if has_pending_confirmation:
        if _CANCEL_RTO_RE.search(nfc) and not re.search(r"(?i)\bno\s+cancel\b", nfc):
            return ClassificationResult(
                intent="cancel_rto",
                confidence=0.96,
                language=lang,
                rto=RtoExtraction(confirm_rto=True, reason_code="no_longer_needed"),
                rule_id="confirm_overridden_by_cancel",
            )
        if _CONFIRM_YES_RE.match(nfc) and not _NEGATION_RE.search(nfc) and not (
            slot or req_date or has_address_signal or has_prepaid_signal or has_orig_addr_signal
        ):
            return ClassificationResult(
                intent="confirm_yes",
                confidence=1.0,
                language=lang,
                rule_id="confirm_yes_exact",
            )
        # Polite confirmation lead-in without any negation, slot/date, or competing intent.
        if (
            not _NEGATION_RE.search(nfc)
            and not (
                slot
                or req_date
                or has_address_signal
                or has_prepaid_signal
                or has_orig_addr_signal
            )
            and not re.search(
                r"(?i)\b(?:maybe|not\s+sure|wait|later|change|edit|wrong|instead|actually|but)\b",
                nfc,
            )
            and re.search(
                r"(?i)(?:^\s*(?:yes|yep|yeah|ok|okay|sure|confirm|haan|han|ha|ji|sahi|theek|thik)"
                r"\b|^\s*(?:हाँ|हां|जी|ठीक|सही)|^\s*(?:ஆம்|ஆமா|ஆமாம்|சரி|உறுதி))",
                nfc,
            )
        ):
            return ClassificationResult(
                intent="confirm_yes",
                confidence=0.96,
                language=lang,
                rule_id="confirm_yes_polite",
            )
        if re.search(r"(?i)\b(?:yes|haan|han|ok)\b", nfc) and (slot or req_date):
            # Compound edit: "yes but evening" -> DO NOT fire write, re-confirm new slot!
            return ClassificationResult(
                intent="reattempt",
                confidence=0.95,
                language=lang,
                reattempt=ReattemptExtraction(requested_date=req_date, slot=slot),
                has_compound_edit=True,
                rule_id="confirm_compound_slot_edit",
            )
        if _CONFIRM_NO_RE.search(nfc) and not (
            has_address_signal or has_prepaid_signal or has_orig_addr_signal
        ):
            return ClassificationResult(
                intent="confirm_no",
                confidence=0.97,
                language=lang,
                rule_id="confirm_no",
            )

    # 5. Original address recovery (after pincode rejection).
    if has_orig_addr_signal:
        return ClassificationResult(
            intent="original_address",
            confidence=0.97,
            language=lang,
            rule_id="original_address",
        )

    # 6. Cancel / RTO (must still confirm explicitly in state machine!).
    if _CANCEL_RTO_RE.search(nfc) and not re.search(r"(?i)\bdon['\u2019]?t\s+cancel\b", nfc):
        reason: Literal["no_longer_needed", "not_ordered", "refused", "other"] = "refused"
        if re.search(
            r"(?i)(?:never\s+ordered|didn['\u2019]?t\s+order|did\s+not\s+order|नहीं\s*किया)",
            nfc,
        ):
            reason = "not_ordered"
        elif re.search(r"(?i)(?:no\s+longer|nahi\s+chahiye|नहीं\s*चाहिए)", nfc):
            reason = "no_longer_needed"
        return ClassificationResult(
            intent="cancel_rto",
            confidence=0.96,
            language=lang,
            rto=RtoExtraction(confirm_rto=True, reason_code=reason),
            rule_id="cancel_rto",
        )

    # 7. Prepaid switch.
    if has_prepaid_signal:
        return ClassificationResult(
            intent="prepaid_switch",
            confidence=0.97,
            language=lang,
            prepaid=PrepaidExtraction(switch_to_prepaid=True),
            rule_id="prepaid_switch",
        )

    # 8. Address update (keywords OR 6-digit pincode OR bad pincode candidate).
    if has_address_signal:
        addr = extract_address(nfc)
        conf = 0.96 if (addr.pincode or addr.city) else 0.95
        return ClassificationResult(
            intent="address_update",
            confidence=conf,
            language=lang,
            address=addr,
            rule_id="address_update",
        )

    # 9. Off-topic check beats incidental date words like "today" when no delivery word exists.
    _has_delivery_signal = bool(
        re.search(
            r"(?i)(?:\b(?:deliver(?:y)?|re[\s\-]?attempt|reschedule|order|parcel|cod|"
            r"bhej(?:o|na)?|morning|afternoon|evening|subah|dopahar|shaam|sham)\b"
            r"|डिलीवरी|भेज|सुबह|दोपहर|शाम|காலை|மதியம்|மாலை|டெலிவரி)",
            nfc,
        )
    )
    if _OFF_TOPIC_RE.search(nfc) and not _has_delivery_signal:
        return ClassificationResult(
            intent="off_topic",
            confidence=0.96,
            language=lang,
            rule_id="off_topic_redirect",
        )

    # 10. Re-attempt date / slot.
    if req_date is not None or slot is not None:
        return ClassificationResult(
            intent="reattempt",
            confidence=0.96 if (req_date and slot) else 0.95,
            language=lang,
            reattempt=ReattemptExtraction(requested_date=req_date, slot=slot),
            rule_id="reattempt_date_or_slot",
        )

    # 11. Off-topic redirect fallback.
    if _OFF_TOPIC_RE.search(nfc):
        return ClassificationResult(
            intent="off_topic",
            confidence=0.96,
            language=lang,
            rule_id="off_topic_redirect",
        )

    # 11. Unclear / low confidence -> deterministic clarify (max 2 turns -> ops escalation).
    return ClassificationResult(
        intent="unknown",
        confidence=0.30,
        language=lang,
        rule_id="fallback_unknown",
    )
