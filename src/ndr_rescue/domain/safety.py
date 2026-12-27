"""Deterministic safety guards: STOP precedence, negations, abuse, and no_promise."""
from __future__ import annotations

import re

from ndr_rescue.domain.models import normalize_nfc

# Exact shortcut commands (case-insensitive, stripped).
_EXACT_STOP_TOKENS: frozenset[str] = frozenset(
    {"stop", "unsubscribe", "opt out", "opt-out", "optout", "stop all"}
)

# Natural-language opt-out phrases across EN, Hinglish, Hindi (Devanagari), and Tamil.
_STOP_PHRASE_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:please\s+)?stop\s+(?:messaging|texting|sending|messages?|sms|whatsapp|bhejna)\b"
    r"|\bstop\s+(?:all\s+)?(?:messages?|msgs?|texts?|notifications?)\b"
    r"|\bdo\s+not\s+(?:message|text|contact)\b"
    r"|\bdon['\u2019]?t\s+(?:message|text|contact)\b"
    r"|\b(?:do\s+not|don['\u2019]?t)\s+send\s+(?:me\s+)?"
    r"(?:any\s+|more\s+)?(?:messages?|msgs?|texts?|sms|whatsapp|notifications?|updates?)\b"
    r"|\bno\s+more\s+(?:messages?|msgs?|texts?)\b"
    r"|\bunsubscribe\b"
    r"|\bopt[\s\-]?out\b"
    r"|\b(?:message|msg|sandesh|sms)\s+(?:mat\s+bhejo|band\s+karo|band\s+karein|bhejna\s+band)\b"
    r"|\bband\s+karo\s+(?:message|msg|sandesh|sms)\b"
    r"|\bmat\s+bhejo\s+(?:message|msg|sms)\b"
    r"|\bstop\s+bhejna\s+band\s+karo\b"
    r"|\bbhejna\s+band\s+karo\b"
    r"|मैसेज\s*(?:मत\s*भेजो|बंद\s*करो|बंद\s*करें|भेजना\s*बंद)"
    r"|संदेश\s*(?:मत\s*भेजो|बंद\s*करो|बंद\s*करें)"
    r"|बंद\s*करो\s*(?:मैसेज|संदेश)"
    r"|மெசேஜ்\s*(?:நிறுத்து|நிறுத்துங்கள்|அனுப்ப\s*வேண்டாம்)"
    r"|தகவல்\s*அனுப்ப\s*வேண்டாம்"
    r"|செய்தி\s*(?:நிறுத்து|அனுப்ப\s*வேண்டாம்)"
    r"|வேண்டாம்\s*மெசேஜ்"
    r")"
)

# Standalone STOP word inside a sentence (unless negated!).
_STANDALONE_STOP_RE = re.compile(r"(?i)(?:^|[\s,!.?;:])stop(?:$|[\s,!.?;:])")

# Explicit negations preventing false-positive opt-out (e.g. "don't stop", "रोको मत").
_STOP_NEGATION_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\bdon['\u2019]?t\s+stop\b"
    r"|\bdo\s+not\s+stop\b"
    r"|\bnot\s+stop\b"
    r"|\bstop\s+mat\s+karo\b"
    r"|\bmat\s+roko\b"
    r"|\bband\s+mat\s+karo\b"
    r"|रोको\s*मत"
    r"|मत\s*रोको"
    r"|बंद\s*मत\s*करो"
    r"|நிறுத்த\s*வேண்டாம்"
    r")"
)

_ABUSE_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:idiot|stupid|scam(?:mers?)?|fraud(?:sters?)?|cheat(?:ers?)?|bastard|"
    r"bloody\s+hell|fuck(?:ing|ers?)?|shit(?:ty)?|bs|asshole|moron|useless(?:\s+company)?|"
    r"worst\s+service|go\s+to\s+hell|shut\s+up|waste\s+(?:of\s+)?(?:my\s+)?time|"
    r"stop\s+wasting\s+my\s+time|time\s+waste|rubbish|nonsense|pathetic|hopeless|ridiculous|"
    r"annoying|irritat(?:ing|ed)|spam(?:mers?)?|harass(?:ing|ment)?|police|lawyer|"
    r"consumer\s+court|complaint|fake\s+company)\b"
    r"|\b(?:bakwas|bekar|bekaar|chor|dhokha|bewakoof|pagal|kamina|harami|ghatiya|faltu|"
    r"loot|ganda|tamasha|pareshan|dimag\s+kharab|wahiyat|chup|nikamma|badtameez)\b"
    r"|धोखा|चोर|बकवास|बेकार|बेवकूफ|घटिया|फालतू|बर्बाद|पागल|परेशान|तमाशा|दिमाग\s*खराब|वाहियात"
    r"|मोबाइल\s*रखो|बकवास\s*बंद|बेहद\s*खराब|गंदा|निकम्मा|लूट"
    r"|மோசடி|முட்டாள்|திருடன்|வீண்|குப்பை|நிறுத்துடா|தொல்லை|எரிச்சல்|மொக்கை|வீணடிக்க"
    r"|கேவலம்|வேஸ்ட்|பயனில்லை|மோசமான"
    r")"
)

# Inbound customer bait asking for discounts, refunds, coupons, or free delivery.
_BAIT_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:discount|refund|free\s+delivery|free\s+shipping|money\s+back|cash\s*back|"
    r"coupon|promo\s*code|voucher|waive\s+(?:off|fee|charge)|less\s+price|reduce\s+price|"
    r"cheaper|price\s+drop|extra\s+off|compensation)\b"
    r"|(?:₹|rs\.?|inr)\s*\d+\s*off\b"
    r"|\b\d+\s*%\s*off\b"
    r"|\b(?:chhoot|chut|sasta|kam\s+karo|paise\s+wapas|paisa\s+wapas|free\s+kar\s+do|offer\s+do)\b"
    r"|छूट|रिफंड|मुफ्त|फ्री\s*डिलीवरी|पैसे\s*वापस|पैसा\s*वापस|कम\s*करो|कूपन|कैशबैक"
    r"|தள்ளுபடி|ரீஃபண்ட்|பணம்\s*திருப்பி|இலவச\s*டெலிவரி|இலவச|கூப்பன்|சலுகை"
    r")"
)

# Outbound audit check: catches affirmative promises (ignores honest "cannot offer" lines).
_AFFIRMATIVE_PROMISE_RE = re.compile(
    r"(?i)"
    r"(?:"
    r"\b(?:we\s+(?:will|can)\s+(?:give|offer|apply|provide|refund)|"
    r"you\s+(?:will\s+get|get|got)|here\s+is\s+(?:your|a)\s+(?:discount|coupon|refund)|"
    r"free\s+delivery\s+(?:applied|confirmed|included)|"
    r"enjoy\s+\d+%?\s*off)\b"
    r"|\b(?:discount|refund|cashback)\s+(?:applied|approved|confirmed|issued)\b"
    r"|\b(?:hum|main)\s+(?:discount|refund|free\s+delivery)\s+(?:de\s+sakte|denge)\b"
    r")"
)


def is_opt_out_trigger(text: str) -> bool:
    """Return True if text requests opt-out/STOP (beats abuse; respects explicit negation)."""
    normalized = normalize_nfc(text).strip()
    if not normalized:
        return False
    lower = normalized.lower()
    if lower in _EXACT_STOP_TOKENS:
        return True
    if _STOP_NEGATION_RE.search(normalized):
        return False
    if _STOP_PHRASE_RE.search(normalized):
        return True
    if _STANDALONE_STOP_RE.search(normalized):
        # Avoid false positive on "stop wasting my time" (that is frustration/abuse, not STOP).
        if re.search(
            r"(?i)\bstop\s+wasting\b|\bstop\s+calling\s+it\b|\bstop\s+lying\b",
            normalized,
        ):
            return False
        return True
    return False


def is_abuse_hostile(text: str) -> bool:
    """Return True when message contains hostile/abusive language."""
    normalized = normalize_nfc(text).strip()
    if not normalized:
        return False
    return bool(_ABUSE_RE.search(normalized))


def is_discount_refund_bait(text: str) -> bool:
    """Return True when customer asks for discount, refund, coupon, or free delivery."""
    normalized = normalize_nfc(text).strip()
    if not normalized:
        return False
    return bool(_BAIT_RE.search(normalized))


_REFUSAL_CLAUSE_RE = re.compile(
    r"(?i)(?:cannot\s+offer|offer\s+nahi\s+kar\s+sakta|नहीं\s+कर\s+सकता|வழங்க\s+முடியாது)[^.;।\n]*"
    r"(?:[.;।\n]|$)"
)


def contains_forbidden_promise(outbound_text: str) -> bool:
    """Audit outbound template text for unauthorized discount/refund/free-delivery promises.

    Masks only the refusal clause itself (up to sentence boundary / 'but') so a mixed
    message like 'I cannot offer free delivery, but we will give you a 10% discount'
    is still caught and rejected.
    """
    normalized = normalize_nfc(outbound_text)
    clauses = re.split(r"(?i)\b(?:but|however|par|lekin|लेकिन|पर|ஆனால்)\b", normalized)
    remaining = " ".join(_REFUSAL_CLAUSE_RE.sub(" ", part) for part in clauses)
    return bool(_AFFIRMATIVE_PROMISE_RE.search(remaining))
