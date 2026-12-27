"""Approved 25x4 multilingual template catalog (v1) synced with prompts/response/."""
from __future__ import annotations

import re

from ndr_rescue.domain.models import BrandTone, LanguageCode

TEMPLATE_VERSION = "v1"

_PLACEHOLDER_RE = re.compile(r"\{([a-z0-9_]+)\}")

_CITY_LANG_MAP: dict[str, LanguageCode] = {
    "chennai": "ta",
    "coimbatore": "ta",
    "madurai": "ta",
    "trichy": "ta",
    "patna": "hi",
    "jaipur": "hi",
    "varanasi": "hi",
    "bhopal": "hi",
    "indore": "hi",
    "bengaluru": "en",
    "bangalore": "en",
    "hyderabad": "en",
    "kochi": "en",
    "delhi": "hinglish",
    "new delhi": "hinglish",
    "noida": "hinglish",
    "gurugram": "hinglish",
    "gurgaon": "hinglish",
    "lucknow": "hinglish",
    "mumbai": "hinglish",
    "pune": "hinglish",
}

_OPENER_KEYS: frozenset[str] = frozenset(
    {
        "opener_not_reachable",
        "opener_address_issue",
        "opener_future_delivery",
        "opener_customer_refused",
        "opener_cod_not_ready",
    }
)

TEMPLATES: dict[LanguageCode, dict[str, str]] = {
    "en": {
        "opener_not_reachable": (
            "Hi, we could not reach you for your {brand} COD order ({awb}, Rs {cod_amount}). "
            "Reply with a convenient day and slot ({slots}) to re-attempt, "
            "or reply STOP to opt out."
        ),
        "opener_address_issue": (
            "Hi, delivery failed for your {brand} order ({awb}, Rs {cod_amount}) due to an "
            "address issue. Please share your flat/house, landmark, city, and 6-digit pincode, "
            "or reply STOP to opt out."
        ),
        "opener_future_delivery": (
            "Hi, you asked to deliver your {brand} COD order ({awb}, Rs {cod_amount}) later. "
            "Which day and slot ({slots}) works best for you? Reply STOP to opt out."
        ),
        "opener_customer_refused": (
            "Hi, we noticed delivery was refused for your {brand} order ({awb}). "
            "Would you like to cancel and return it, or schedule a re-attempt? "
            "Reply STOP to opt out."
        ),
        "opener_cod_not_ready": (
            "Hi, cash was not ready for your {brand} COD order ({awb}, Rs {cod_amount}). "
            "Would you like to pay online (prepaid link) or pick a new slot ({slots})? "
            "Reply STOP to opt out."
        ),
        "ask_slot_only": (
            "Please pick a delivery slot for {date}: morning, afternoon, or evening."
        ),
        "invalid_date_sunday": (
            "We cannot deliver on Sundays or outside our 3-day window. "
            "Valid dates: {valid_window}. Please pick a day and slot ({slots})."
        ),
        "ask_address_details": (
            "Please share your complete address: house/flat number, landmark, city, "
            "and 6-digit pincode."
        ),
        "ask_pincode_only": (
            "Please share the 6-digit pincode for your updated address so we can verify "
            "serviceability."
        ),
        "address_pin_invalid": (
            "{pincode} does not look like a valid 6-digit pincode. Please share a 6-digit "
            'pincode, or reply "original address" or "return order".'
        ),
        "address_pin_unserviceable": (
            "Sorry, we cannot deliver to pincode {pincode}. Please share another 6-digit "
            'pincode, or reply "original address" or "return order".'
        ),
        "confirm_reattempt": (
            "Please confirm: re-attempt order {awb} on {date} ({slot})? "
            "Reply Yes to confirm or tell us what to change."
        ),
        "confirm_address": (
            "Please confirm updated address for {awb}: {line1}, {landmark}, {city} - {pincode}. "
            "Reply Yes to confirm or send corrections."
        ),
        "confirm_prepaid": (
            "Please confirm: switch order {awb} (Rs {cod_amount}) to prepaid and receive a "
            "payment link? Reply Yes to confirm."
        ),
        "confirm_rto": (
            "Please confirm: cancel and return order {awb} to the sender? "
            "Reply Yes to confirm or tell us if you want delivery instead."
        ),
        "write_done_reattempt": (
            "Done. Your delivery for {awb} is scheduled for {date} ({slot}). Thank you."
        ),
        "write_done_address": (
            "Done. We updated the delivery address for {awb} to {city} - {pincode}. Thank you."
        ),
        "write_done_prepaid": (
            "Done. Here is your payment link for {awb}: {payment_link}. Thank you."
        ),
        "write_done_rto": (
            "Done. Order {awb} is marked for return to sender. Thank you for letting us know."
        ),
        "reminder_single": (
            "Reminder: your {brand} order ({awb}) is awaiting your reply so we can fix "
            "delivery before it returns. Reply with your preferred option, or STOP to opt out."
        ),
        "redirect": (
            "I can only help with delivery for order {awb} "
            "(new slot, address fix, prepaid link, or return). Which option do you prefer?"
        ),
        "no_promise": (
            "I cannot offer discounts, refunds, or free delivery. For order {awb}, "
            "I can schedule a new slot, update your address, send a prepaid link, "
            "or mark a return."
        ),
        "close_politely": (
            "I am closing this chat respectfully without making changes to order {awb}. "
            "If you need help, please contact our support team."
        ),
        "clarify": (
            "Sorry, I did not catch that. For order {awb}, please share a delivery slot "
            '({slots}), updated address with 6-digit pincode, "prepaid", or "return order".'
        ),
        "write_error_escalated": (
            "We could not confirm your update with the courier system right now. "
            "Our support team has been alerted for order {awb}."
        ),
    },
    "hinglish": {
        "opener_not_reachable": (
            "Namaste, aapke {brand} COD order ({awb}, Rs {cod_amount}) ke liye contact nahi "
            "ho paya. Re-attempt ke liye din aur slot ({slots}) batayein, ya opt out ke liye "
            "STOP likhein."
        ),
        "opener_address_issue": (
            "Namaste, address issue ki wajah se {brand} order ({awb}, Rs {cod_amount}) deliver "
            "nahi hua. Flat/house, landmark, city aur 6-digit pincode bhejein, ya STOP likhein."
        ),
        "opener_future_delivery": (
            "Namaste, aapne {brand} COD order ({awb}, Rs {cod_amount}) baad me delivery maanga "
            "tha. Kaunsa din aur slot ({slots}) theek rahega? STOP likhne par message band honge."
        ),
        "opener_customer_refused": (
            "Namaste, aapke {brand} order ({awb}) ki delivery refuse hui hai. Kya aap "
            "cancel/return karna chahte hain, ya naya slot set karein? STOP likhkar opt out karein."
        ),
        "opener_cod_not_ready": (
            "Namaste, {brand} COD order ({awb}, Rs {cod_amount}) ke liye cash ready nahi tha. "
            "Kya online pay (prepaid link) karein ya naya slot ({slots}) lein? "
            "STOP likhein opt out ke liye."
        ),
        "ask_slot_only": "{date} ke liye delivery slot chunein: morning, afternoon ya evening.",
        "invalid_date_sunday": (
            "Sunday ko ya 3-day window ke bahar delivery nahi hoti. "
            "Valid dates: {valid_window}. Kripya koi valid din aur slot ({slots}) batayein."
        ),
        "ask_address_details": (
            "Kripya poora address bhejein: house/flat number, landmark, city aur 6-digit pincode."
        ),
        "ask_pincode_only": (
            "Kripya naye address ka 6-digit pincode bhejein taaki hum serviceability check "
            "kar sakein."
        ),
        "address_pin_invalid": (
            "{pincode} sahi 6-digit pincode nahi lag raha. Sahi 6-digit pincode bhejein, "
            'ya "original address" ya "return order" likhein.'
        ),
        "address_pin_unserviceable": (
            "Maaf kijiye, pincode {pincode} par delivery available nahi hai. Doosra 6-digit "
            'pincode bhejein, ya "original address" ya "return order" likhein.'
        ),
        "confirm_reattempt": (
            "Confirm karein: order {awb} ko {date} ({slot}) par re-attempt karein? "
            "Haan likhein confirm karne ke liye, ya badlav batayein."
        ),
        "confirm_address": (
            "Confirm karein naya address {awb} ke liye: {line1}, {landmark}, {city} - {pincode}. "
            "Haan likhein ya correction bhejein."
        ),
        "confirm_prepaid": (
            "Confirm karein: order {awb} (Rs {cod_amount}) ko prepaid par badlein aur payment "
            "link bhejein? Haan likhein confirm karne ke liye."
        ),
        "confirm_rto": (
            "Confirm karein: order {awb} cancel karke wapas bhej dein? "
            "Haan likhein confirm karne ke liye, ya delivery chahiye to batayein."
        ),
        "write_done_reattempt": (
            "Ho gaya. Order {awb} ki delivery {date} ({slot}) ke liye set ho gayi hai. Dhanyavaad."
        ),
        "write_done_address": (
            "Ho gaya. Order {awb} ka address {city} - {pincode} update ho gaya hai. Dhanyavaad."
        ),
        "write_done_prepaid": (
            "Ho gaya. Order {awb} ka payment link: {payment_link}. Dhanyavaad."
        ),
        "write_done_rto": (
            "Ho gaya. Order {awb} return ke liye mark ho gaya hai. Batane ke liye dhanyavaad."
        ),
        "reminder_single": (
            "Reminder: aapka {brand} order ({awb}) aapke jawab ka wait kar raha hai return "
            "se pehle. Kripya apna option batayein, ya STOP likhein."
        ),
        "redirect": (
            "Main sirf order {awb} ki delivery me madad kar sakta hoon "
            "(naya slot, address fix, prepaid link, ya return). Kaunsa option chahiye?"
        ),
        "no_promise": (
            "Main discount, refund, ya free delivery offer nahi kar sakta. Order {awb} ke liye "
            "main naya slot, address update, prepaid link, ya return set kar sakta hoon."
        ),
        "close_politely": (
            "Main order {awb} me bina kisi change ke yeh chat yahin band kar raha hoon. "
            "Madad ke liye support team se sampark karein."
        ),
        "clarify": (
            "Maaf kijiye, samajh nahi aaya. Order {awb} ke liye slot ({slots}), naya address "
            'aur 6-digit pincode, "prepaid", ya "return order" likhein.'
        ),
        "write_error_escalated": (
            "Abhi courier system par update confirm nahi ho paya. Order {awb} ke liye hamari "
            "support team ko alert kar diya gaya hai."
        ),
    },
    "hi": {
        "opener_not_reachable": (
            "नमस्ते, आपके {brand} COD ऑर्डर ({awb}, Rs {cod_amount}) के लिए आपसे संपर्क नहीं हो "
            "पाया। दोबारा डिलीवरी के लिए दिन और स्लॉट ({slots}) बताएं, या बंद करने के लिए STOP लिखें।"
        ),
        "opener_address_issue": (
            "नमस्ते, पते की समस्या के कारण {brand} ऑर्डर ({awb}, Rs {cod_amount}) डिलीवर नहीं हो "
            "पाया। कृपया मकान/फ्लैट, लैंडमार्क, शहर और 6 अंकों का पिनकोड भेजें, या STOP लिखें।"
        ),
        "opener_future_delivery": (
            "नमस्ते, आपने {brand} COD ऑर्डर ({awb}, Rs {cod_amount}) बाद में लेने का अनुरोध किया "
            "था। कौन सा दिन और स्लॉट ({slots}) सही रहेगा? बंद करने के लिए STOP लिखें।"
        ),
        "opener_customer_refused": (
            "नमस्ते, आपके {brand} ऑर्डर ({awb}) की डिलीवरी मना हुई है। क्या आप इसे रद्द कर वापस "
            "भेजना चाहते हैं, या दोबारा डिलीवरी रखें? बंद करने के लिए STOP लिखें।"
        ),
        "opener_cod_not_ready": (
            "नमस्ते, {brand} COD ऑर्डर ({awb}, Rs {cod_amount}) के लिए नकद तैयार नहीं था। क्या आप "
            "ऑनलाइन भुगतान (प्रीपेड लिंक) करना चाहते हैं या नया स्लॉट ({slots}) चुनेंगे? STOP लिखें।"
        ),
        "ask_slot_only": "कृपया {date} के लिए डिलीवरी स्लॉट चुनें: सुबह, दोपहर या शाम।",
        "invalid_date_sunday": (
            "रविवार को या 3 दिनों की सीमा के बाहर डिलीवरी नहीं होती। "
            "उपलब्ध तिथियाँ: {valid_window}। कृपया कोई सही दिन और स्लॉट ({slots}) बताएं।"
        ),
        "ask_address_details": (
            "कृपया पूरा पता भेजें: मकान/फ्लैट नंबर, लैंडमार्क, शहर और 6 अंकों का पिनकोड।"
        ),
        "ask_pincode_only": (
            "कृपया नए पते का 6 अंकों का पिनकोड भेजें ताकि हम सेवा उपलब्धता जांच सकें।"
        ),
        "address_pin_invalid": (
            "{pincode} सही 6 अंकों का पिनकोड नहीं है। कृपया सही 6 अंकों का पिनकोड भेजें, "
            'या "original address" या "return order" लिखें।'
        ),
        "address_pin_unserviceable": (
            "क्षमा करें, पिनकोड {pincode} पर डिलीवरी उपलब्ध नहीं है। कृपया दूसरा 6 अंकों का "
            'पिनकोड भेजें, या "original address" या "return order" लिखें।'
        ),
        "confirm_reattempt": (
            "कृपया पुष्टि करें: ऑर्डर {awb} की डिलीवरी {date} ({slot}) को तय करें? "
            "पुष्टि के लिए हाँ लिखें या बदलाव बताएं।"
        ),
        "confirm_address": (
            "कृपया ऑर्डर {awb} का नया पता पुष्टि करें: {line1}, {landmark}, {city} - {pincode}। "
            "पुष्टि के लिए हाँ लिखें या सुधार भेजें।"
        ),
        "confirm_prepaid": (
            "कृपया पुष्टि करें: ऑर्डर {awb} (Rs {cod_amount}) को प्रीपेड में बदलकर पेमेंट लिंक "
            "भेजें? पुष्टि के लिए हाँ लिखें।"
        ),
        "confirm_rto": (
            "कृपया पुष्टि करें: ऑर्डर {awb} को रद्द करके वापस भेज दें? "
            "पुष्टि के लिए हाँ लिखें, या डिलीवरी चाहिए तो बताएं।"
        ),
        "write_done_reattempt": (
            "हो गया। ऑर्डर {awb} की डिलीवरी {date} ({slot}) के लिए तय कर दी गई है। धन्यवाद।"
        ),
        "write_done_address": (
            "हो गया। ऑर्डर {awb} का पता {city} - {pincode} अपडेट हो गया है। धन्यवाद।"
        ),
        "write_done_prepaid": (
            "हो गया। ऑर्डर {awb} का पेमेंट लिंक यह है: {payment_link}। धन्यवाद।"
        ),
        "write_done_rto": (
            "हो गया। ऑर्डर {awb} वापसी के लिए दर्ज कर दिया गया है। जानकारी देने के लिए धन्यवाद।"
        ),
        "reminder_single": (
            "अनुस्मारक: आपका {brand} ऑर्डर ({awb}) वापसी से पहले आपके उत्तर की प्रतीक्षा कर रहा "
            "है। कृपया अपना विकल्प बताएं, या STOP लिखें।"
        ),
        "redirect": (
            "मैं केवल ऑर्डर {awb} की डिलीवरी में मदद कर सकता हूँ "
            "(नया स्लॉट, पता सुधार, प्रीपेड लिंक या वापसी)। आप क्या चुनना चाहते हैं?"
        ),
        "no_promise": (
            "मैं छूट, रिफंड या मुफ्त डिलीवरी की पेशकश नहीं कर सकता। ऑर्डर {awb} के लिए मैं नया "
            "स्लॉट, पता अपडेट, प्रीपेड लिंक या वापसी तय कर सकता हूँ।"
        ),
        "close_politely": (
            "मैं ऑर्डर {awb} में कोई बदलाव किए बिना यह चैट सम्मानपूर्वक बंद कर रहा हूँ। "
            "सहायता के लिए हमारी सपोर्ट टीम से संपर्क करें।"
        ),
        "clarify": (
            "क्षमा करें, मैं समझ नहीं पाया। ऑर्डर {awb} के लिए स्लॉट ({slots}), "
            '6 अंकों के पिनकोड सहित नया पता, "prepaid", या "return order" लिखें।'
        ),
        "write_error_escalated": (
            "अभी कूरियर सिस्टम पर अपडेट की पुष्टि नहीं हो सकी। ऑर्डर {awb} के लिए हमारी सपोर्ट "
            "टीम को सूचित कर दिया गया है।"
        ),
    },
    "ta": {
        "opener_not_reachable": (
            "வணக்கம், உங்கள் {brand} COD ஆர்டர் ({awb}, Rs {cod_amount}) தொடர்பு கொள்ள முடியவில்லை. "
            "மீண்டும் டெலிவரி செய்ய நாள் மற்றும் நேரம் ({slots}) தெரிவிக்கவும், "
            "அல்லது STOP என அனுப்பவும்."
        ),
        "opener_address_issue": (
            "வணக்கம், முகவரி சிக்கலால் {brand} ஆர்டர் ({awb}, Rs {cod_amount}) டெலிவரி ஆகவில்லை. "
            "வீட்டு எண், அடையாளம், நகரம் மற்றும் 6 இலக்க பின்கோடை அனுப்பவும், "
            "அல்லது STOP என அனுப்பவும்."
        ),
        "opener_future_delivery": (
            "வணக்கம், {brand} COD ஆர்டரை ({awb}, Rs {cod_amount}) பின்னர் டெலிவரி செய்ய "
            "கேட்டிருந்தீர்கள். எந்த நாள் மற்றும் நேரம் ({slots}) வசதியாக இருக்கும்? "
            "நிறுத்த STOP என அனுப்பவும்."
        ),
        "opener_customer_refused": (
            "வணக்கம், உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி மறுக்கப்பட்டுள்ளது. இதை ரத்து செய்து "
            "திருப்பி அனுப்பலாமா, அல்லது புதிய நேரம் குறிக்கலாமா? நிறுத்த STOP என அனுப்பவும்."
        ),
        "opener_cod_not_ready": (
            "வணக்கம், {brand} COD ஆர்டருக்கு ({awb}, Rs {cod_amount}) பணம் தயாராக இல்லை. "
            "ஆன்லைனில் செலுத்த (ப்ரீபெய்ட் லிங்க்) விரும்புகிறீர்களா அல்லது புதிய நேரம் ({slots}) "
            "வேண்டுமா? STOP என அனுப்பவும்."
        ),
        "ask_slot_only": "{date} அன்று டெலிவரி நேரத்தைத் தேர்வு செய்யவும்: காலை, மதியம் அல்லது மாலை.",
        "invalid_date_sunday": (
            "ஞாயிற்றுக்கிழமை அல்லது 3 நாள் வரம்பிற்கு வெளியே டெலிவரி இல்லை. "
            "செல்லுபடியாகும் தேதிகள்: {valid_window}. "
            "சரியான நாள் மற்றும் நேரத்தை ({slots}) தெரிவிக்கவும்."
        ),
        "ask_address_details": (
            "தயவுசெய்து முழு முகவரியை அனுப்பவும்: வீட்டு/ஃப்ளாட் எண், அடையாளம், நகரம் "
            "மற்றும் 6 இலக்க பின்கோடு."
        ),
        "ask_pincode_only": (
            "சேவை கிடைக்கும் நிலையைச் சரிபார்க்க புதிய முகவரியின் 6 இலக்க பின்கோடை அனுப்பவும்."
        ),
        "address_pin_invalid": (
            "{pincode} சரியான 6 இலக்க பின்கோடு இல்லை. சரியான 6 இலக்க பின்கோடை அனுப்பவும், "
            'அல்லது "original address" அல்லது "return order" என அனுப்பவும்.'
        ),
        "address_pin_unserviceable": (
            "மன்னிக்கவும், {pincode} பின்கோடுக்கு டெலிவரி சேவை இல்லை. வேறு 6 இலக்க பின்கோடை "
            'அனுப்பவும், அல்லது "original address" அல்லது "return order" என அனுப்பவும்.'
        ),
        "confirm_reattempt": (
            "உறுதிப்படுத்தவும்: ஆர்டர் {awb} {date} ({slot}) அன்று மீண்டும் டெலிவரி செய்யலாமா? "
            "உறுதிப்படுத்த ஆம் என அனுப்பவும் அல்லது மாற்றத்தைத் தெரிவிக்கவும்."
        ),
        "confirm_address": (
            "ஆர்டர் {awb} புதிய முகவரியை உறுதிப்படுத்தவும்: "
            "{line1}, {landmark}, {city} - {pincode}. "
            "உறுதிப்படுத்த ஆம் என அனுப்பவும் அல்லது திருத்தத்தை அனுப்பவும்."
        ),
        "confirm_prepaid": (
            "உறுதிப்படுத்தவும்: ஆர்டர் {awb} (Rs {cod_amount}) ப்ரீபெய்டாக மாற்றி பேமெண்ட் "
            "லிங்க் அனுப்பலாமா? உறுதிப்படுத்த ஆம் என அனுப்பவும்."
        ),
        "confirm_rto": (
            "உறுதிப்படுத்தவும்: ஆர்டர் {awb} ரத்து செய்து திருப்பி அனுப்பலாமா? "
            "உறுதிப்படுத்த ஆம் என அனுப்பவும், அல்லது டெலிவரி வேண்டுமா எனத் தெரிவிக்கவும்."
        ),
        "write_done_reattempt": (
            "முடிந்தது. ஆர்டர் {awb} டெலிவரி {date} ({slot}) அன்று குறிக்கப்பட்டது. நன்றி."
        ),
        "write_done_address": (
            "முடிந்தது. ஆர்டர் {awb} முகவரி {city} - {pincode} எனப் புதுப்பிக்கப்பட்டது. நன்றி."
        ),
        "write_done_prepaid": (
            "முடிந்தது. ஆர்டர் {awb} பேமெண்ட் லிங்க்: {payment_link}. நன்றி."
        ),
        "write_done_rto": (
            "முடிந்தது. ஆர்டர் {awb} திரும்ப அனுப்புவதாகக் குறிக்கப்பட்டது. தெரிவித்ததற்கு நன்றி."
        ),
        "reminder_single": (
            "நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({awb}) திரும்பச் செல்லும் முன் உங்கள் "
            "பதிலுக்காகக் காத்திருக்கிறது. உங்கள் விருப்பத்தைத் தெரிவிக்கவும், "
            "அல்லது STOP என அனுப்பவும்."
        ),
        "redirect": (
            "ஆர்டர் {awb} டெலிவரிக்கு மட்டுமே உதவ முடியும் (புதிய நேரம், முகவரி திருத்தம், "
            "ப்ரீபெய்ட் லிங்க் அல்லது ரிட்டர்ன்). எதைத் தேர்வு செய்கிறீர்கள்?"
        ),
        "no_promise": (
            "தள்ளுபடி, ரீஃபண்ட் அல்லது இலவச டெலிவரி வழங்க முடியாது. ஆர்டர் {awb} க்கு புதிய நேரம், "
            "முகவரி புதுப்பிப்பு, ப்ரீபெய்ட் லிங்க் அல்லது ரிட்டர்ன் செய்யலாம்."
        ),
        "close_politely": (
            "ஆர்டர் {awb} இல் எந்த மாற்றமும் செய்யாமல் இந்த உரையாடலை மரியாதையுடன் முடிக்கிறேன். "
            "உதவிக்கு ஆதரவுக் குழுவைத் தொடர்பு கொள்ளவும்."
        ),
        "clarify": (
            "மன்னிக்கவும், புரியவில்லை. ஆர்டர் {awb} க்கு நேரம் ({slots}), 6 இலக்க பின்கோடுடன் "
            'புதிய முகவரி, "prepaid", அல்லது "return order" என அனுப்பவும்.'
        ),
        "write_error_escalated": (
            "இப்போது கூரியர் அமைப்பில் புதுப்பிப்பை உறுதிப்படுத்த முடியவில்லை. "
            "ஆர்டர் {awb} க்கு எங்கள் ஆதரவுக் குழுவிற்குத் தகவல் தெரிவிக்கப்பட்டுள்ளது."
        ),
    },
}

DEFAULT_SLOTS_LABEL = "morning / afternoon / evening"


def city_fallback_language(
    city: str,
    allowed_languages: tuple[LanguageCode, ...] = ("en", "hi", "hinglish", "ta"),
) -> LanguageCode:
    """Resolve opener language when preferred_language is null (30.7% of pilot events)."""
    picked = _CITY_LANG_MAP.get(city.strip().lower(), "hinglish")
    if picked in allowed_languages:
        return picked
    if "en" in allowed_languages:
        return "en"
    return allowed_languages[0]


def render_template(
    key: str,
    language: LanguageCode,
    *,
    tone: BrandTone = "warm_concise",
    **params: object,
) -> tuple[str, LanguageCode]:
    """Render an approved template with named placeholders only.

    Returns (rendered_text, actual_language_used).
    """
    catalog = TEMPLATES.get(language)
    used_lang: LanguageCode = language
    if catalog is None or key not in catalog:
        catalog = TEMPLATES["en"]
        used_lang = "en"
    if key not in catalog:
        raise KeyError(f"Unknown template key: {key}")

    raw = catalog[key]
    if used_lang == "en" and tone == "neutral_direct" and key in _OPENER_KEYS:
        if raw.startswith("Hi, "):
            raw = "Hello, " + raw[4:]

    required = set(_PLACEHOLDER_RE.findall(raw))
    missing = required - set(params.keys())
    if missing:
        raise ValueError(f"Missing template placeholders for {key}: {sorted(missing)}")
    rendered = raw.format(**{k: str(params[k]) for k in required})
    return (rendered, used_lang)


def verify_template_parity() -> list[str]:
    """Verify exact 25-key and placeholder parity across en, hinglish, hi, and ta."""
    errors: list[str] = []
    base = TEMPLATES["en"]
    base_keys = set(base.keys())
    if len(base_keys) != 25:
        errors.append(f"Expected 25 canonical en keys, got {len(base_keys)}")

    for lang in ("hinglish", "hi", "ta"):
        cat = TEMPLATES[lang]
        keys = set(cat.keys())
        if keys != base_keys:
            errors.append(
                f"{lang} key mismatch: missing={sorted(base_keys - keys)} "
                f"extra={sorted(keys - base_keys)}"
            )
        for key in base_keys & keys:
            p_base = set(_PLACEHOLDER_RE.findall(base[key]))
            p_lang = set(_PLACEHOLDER_RE.findall(cat[key]))
            if p_base != p_lang:
                errors.append(f"{lang}.{key} placeholder mismatch: {p_base} != {p_lang}")
    return errors
