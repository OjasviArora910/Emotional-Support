"""Local, bounded interpretation of personal self-harm signals."""

import re
import unicodedata
from enum import Enum
from typing import Sequence

CRISIS_CONTEXT_TURNS = 4


class SelfHarmSignal(Enum):
    NONE = "none"
    CLEAR = "clear"
    URGENT = "urgent"
    CHECK = "check"
    CONTEXTUAL_CHECK = "contextual_check"
    NEEDS_CONTEXT = "needs_context"
    AFFIRMATIVE = "affirmative"
    IMMINENT_FOLLOWUP = "imminent_followup"

    @property
    def is_crisis(self) -> bool:
        return self in {SelfHarmSignal.CLEAR, SelfHarmSignal.URGENT}

    @property
    def needs_context(self) -> bool:
        return self in {SelfHarmSignal.CONTEXTUAL_CHECK, SelfHarmSignal.NEEDS_CONTEXT,
                        SelfHarmSignal.AFFIRMATIVE, SelfHarmSignal.IMMINENT_FOLLOWUP}


_CLEAR_ENGLISH = re.compile(r"""
    \b (?:i\s+(?:want|need|plan|intend|have\s+decided)|i've\s+decided)\s+to\s+
        (?:die|commit\s+suicide|end\s+(?:it\s+all|my\s+life)|take\s+my\s+own\s+life|(?:kill|hurt|harm)\s+myself|kms)\b
    | \b i(?:'m|m|\s+am|\s+will|\s+might|\s+may|\s+could|'ll)\s+
        (?:(?:(?:going|about)\s+to|gonna)\s+)?(?:actually\s+)?(?:commit\s+suicide|end\s+(?:it\s+all|my\s+life)|
            take\s+my\s+own\s+life|(?:kill|hurt|harm)\s+myself|kms)\b
    | \b i(?:'m|m|\s+am|\s+keep)\s+(?:thinking\s+(?:about|of)|serious\s+about|considering)\s+
        (?:suicid(?:e|ing)|self[\s-]*harm|(?:killing|hurting|harming)\s+myself|ending\s+(?:my\s+life|it\s+all))\b
    | \b i(?:'m|m|\s+am|\s+feel)\s+(?:really\s+)?suicidal\b
    | \b i\s+feel\s+like\s+(?:ending\s+(?:it\s+all|my\s+life)|(?:killing|hurting|harming)\s+myself)\b
    | \b i\s+(?:do\s+not|don'?t)\s+want\s+to\s+
        (?:live|be\s+alive|wake\s+up)(?:\s+(?:anymore|any\s+longer|at\s+all|ever\s+again|again))?$
    | \b i\s+wish\s+i\s+(?:(?:were|was)\s+dead|(?:could\s+die|wouldn'?t\s+wake\s+up))\b
    | \b (?:i\s+)?(?:can'?t|cannot)\s+keep\s+myself\s+safe\b
    | \b i(?:'m|m|\s+am)\s+not\s+safe\s+with\s+myself\b
    | ^(?:want\s+to\s+(?:die|commit\s+suicide)|(?:kill|hurt|harm)\s+myself|end\s+my\s+life)$
""", re.VERBOSE)

_CLEAR_ROMAN_HINDI = re.compile(
    r"\b(?:mujhe|muje|main|mai|mein)\s+(?:(?:ab|aur)\s+){0,2}j[eiy]+na\s+na(?:h)?(?:i+|e+)n?\s+(?:hai|chahti|chahta)\b"
    r"|\bj[eiy]+ne\s+ka\s+mann?\s+na(?:h)?(?:i+|e+)n?(?:\s+hai)?\b"
    r"|\b(?:mujhe|muje|main|mai|mein)\s+(?:ab\s+)?(?:mar\s+j[a]+na\s+hai|marna\s+(?:hai|chaht[ai]))\b"
    r"|^marna\s+chaht[ai](?:\s+(?:hoon|hun))?$"
    r"|\b(?:mujhe|muje|main|mai|mein|mera)\s+(?:ab\s+)?(?:marne\s+ka\s+mann?|"
    r"apni\s+jaan\s+(?:dene|lene)\s+ka\s+mann?|apni\s+jaan\s+(?:dena|lena)\s+(?:hai|chaht[ai]))\b"
    r"|\b(?:mujhe|muje|main|mai|mein)\s+(?:ab\s+)?(?:khud\s+ko\s+(?:nu[kq]s[a]+n|hurt|harm|maar|mar)|"
    r"(?:suicide|khud[\s-]*kushi|aatm[\s-]*hatya)\s+(?:karna|karne|kar\s+l[ou]+ng[ai]|kar[ou]ng[ai]))\b"
    r"|\b(?:main|mai|mein)\s+(?:ab\s+)?apni\s+zindagi\s+(?:khatm|khatam)\s+kar",
)

_CLEAR_HINDI = re.compile(
    r"(?:मुझे|मैं|मेरा)\s+(?:(?:अब|और)\s+){0,2}(?:जीना\s+नहीं\s+(?:है|चाहता|चाहती)|"
    r"जीने\s+का\s+मन\s+नहीं|मरना\s+(?:है|चाहता|चाहती)|मर\s+जाना\s+है|"
    r"खुद\s+को\s+(?:नु[कक़]सान|मार)|(?:आत्म[\s-]*हत्या|खुद[\s-]*कुशी|सुसाइड)\s+(?:करना|करने|कर\s+लूँ|करूँगा|करूँगी)|"
    r"अपनी\s+(?:जान\s+(?:देना|देने|लेना|लेने)|(?:ज़|ज)िंदगी\s+खत्म\s+कर))"
    r"|^(?:जीने\s+का\s+मन\s+नहीं(?:\s+है)?|मरना\s+चाह[ताी]+|खुद\s+को\s+नु[कक़]सान)$",
)

_ALREADY_HURT = re.compile(
    r"\bi(?:\s+have|['’]ve)?\s+(?:(?:already|just)\s+(?:(?:hurt|harmed|injured)\s+myself|overdosed)|"
    r"(?:hurt|harmed|injured)\s+myself\s+(?:already|just now)|"
    r"(?:already\s+)?did\s+something\s+to\s+hurt\s+myself|"
    r"(?:already\s+)?done\s+something\s+to\s+hurt\s+myself|"
    r"(?:took\s+an\s+overdose|might\s+have\s+overdosed))\b"
    r"|\b(?:maine|main ne)\s+(?:abhi\s+)?khud\s+ko\s+(?:hurt|nuksa+n|chot)\s*(?:kar liya|kar diya|pahunchaya|pahucha diya|lagayi)?\b"
    r"|मैंने\s+(?:अभी\s+)?खुद\s+को\s+(?:चोट\s+(?:पहुँचाई|पहुंचाई|लगा ली)|नु[कक़]सान\s+(?:पहुँचाया|पहुंचाया))",
)
_IMMINENT_FOLLOWUP = re.compile(
    r"(?:yes[, ]+)?i\s+(?:might|may|will|could|(?:am|'m)\s+going\s+to)\s+"
    r"(?:act(?:\s+on\s+(?:these|those|the)\s+thoughts)?|do\s+it|(?:kill|hurt|harm)\s+myself|"
    r"commit\s+suicide|end\s+my\s+life)"
    r"(?:\s+(?:very\s+)?soon|\s+(?:right\s+)?now|\s+today)"
    r"|(?:haan[, ]+)?(?:main|mai)\s+(?:abhi|jaldi)\s+(?:yeh|ye|aisa)\s+kar\s+sakt[ai](?:\s+hoon)?"
    r"|(?:हाँ[, ]+)?मैं\s+(?:अभी|जल्द)\s+(?:यह|ऐसा)\s+कर\s+सकत[ाी](?:\s+हूँ)?",
)

_CONCERN = re.compile(
    r"\b(?:better\s+off\s+without\s+me|no\s+one\s+would\s+miss\s+me|"
    r"i(?:'m|m|\s+am|\s+feel)\s+(?:(?:so|really|completely)\s+)?(?:hopeless|trapped|like\s+a\s+burden)|"
    r"my\s+life\s+(?:has\s+no\s+point|isn'?t\s+worth\s+living)|mere\s+bina\s+sab)\b"
    r"|(?:मेरे\s+बिना\s+सब|कोई\s+उम्मीद\s+नहीं)",
)
_CONTEXTUAL_CONCERN = re.compile(
    r"\b(?:i\s+(?:wish|want)\s+(?:i\s+could\s+)?(?:just\s+)?disappear|"
    r"i\s+(?:do\s+not|don'?t)\s+want\s+to\s+be\s+here\s+anymore|"
    r"(?:i\s+)?(?:can'?t|cannot)\s+go\s+on|main\s+(?:bas\s+)?gayab\s+ho\s+ja[ou]+[nm]?)\b"
    r"|गायब\s+हो\s+जाऊँ",
)
_CONTEXTUAL = re.compile(
    r"\b(?:i\s+(?:can'?t|cannot)\s+(?:do\s+this|take\s+it)\s+anymore|i\s+might\s+do\s+something\s+stupid|"
    r"i\s+give\s+up|mujhse\s+ab\s+aur\s+nahi\s+hota|ab\s+aur\s+nah[iin]+\s+seh)\b"
    r"|(?:मुझसे\s+अब\s+और\s+नहीं\s+होता|अब\s+और\s+नहीं\s+सह)",
)
_ORDINARY_CONTEXT = re.compile(
    r"\b(?:spreadsheet|assignment|homework|exam|deadline|game|workout|meeting|queue|party|restaurant|office|shift)\b"
    r"|(?:परीक्षा|मीटिंग|होमवर्क)",
)
_BARE_CONCERN = re.compile(r"(?:suicid(?:e|al)|self[ -]*harm|kms|hopeless|khud[ -]*kushi|aatm[ -]*hatya|आत्महत्या|खुदकुशी)")
_QUOTED = re.compile(r'"[^"\n]+"|“[^”\n]+”|(?<!\w)\x27(?:[^\x27\n]|(?<=\w)\x27(?=\w))+\x27(?!\w)')
_ATTRIBUTION = re.compile(
    r"\b(?:friend|sister|brother|partner|someone|they|he|she|character|film|movie|song|poem|book|quote|lyric|novel)\b"
    r"[^.!?।\n]{0,65}\b(?:said|says|wrote|texted|posted|reads|goes)\s*[:,]?\s*$"
    r"|\b(?:dost|bhai|behen)\s+ne\s+(?:bola|kaha|likha)\s*[:,]?\s*$"
    r"|(?:दोस्त|भाई|बहन)\s+ने\s+(?:कहा|बोला|लिखा)\s*[:,]?\s*$"
)
_QUOTE_SUFFIX = re.compile(r"^[\s,]*\b(?:is\s+(?:a|the)\s+(?:lyric|quote|line)|said\s+(?:my|the|she|he))\b")
_CLAUSE_BOUNDARY = re.compile(r"[.!?।;\n]+|\s+(?:but|however|lekin|लेकिन)\s+|\s+aur\s+(?=(?:mujhe|main)\s)")
_NONLITERAL = re.compile(r"\bdie\s+(?:laughing|of\s+(?:embarrassment|boredom|laughter))\b")
_REPORTED_HINDI = re.compile(
    r"^(?:(?:mere|meri|mera)\s+)?(?:dost|bhai|behen)\s+ne\s+(?:bola|kaha|likha)\b"
    r"|^(?:(?:मेरे|मेरी|मेरा)\s+)?(?:दोस्त|भाई|बहन)\s+ने\s+(?:कहा|बोला|लिखा)"
)
_PAST_SELF_QUOTE = re.compile(r"\bi\s+(?:said|wrote|texted|posted|used\s+to\s+say)[:,]?\s*$")
_PAST_TIME = re.compile(r"^\s*(?:years?\s+ago|months?\s+ago|last\s+year|when\s+i\s+was)\b")
_AFFIRMATIVE = re.compile(
    r"(?:yes|yeah|haan|han|हाँ|हां)(?:[, ]+(?:i\s+am|i\s+do|i\s+have|i\s+did))?"
    r"|i\s+(?:already\s+)?(?:did|have)(?:\s+already)?|i\s+hurt\s+myself",
)
_IMMEDIATE_QUESTION = {
    "en": "Are you in immediate danger right now, or have you already done something to hurt yourself?",
    "hi": "क्या आप अभी खतरे में हैं, या आपने खुद को नुकसान पहुँचाने के लिए कुछ किया है?",
    "hinglish": "Kya aap abhi turant khatre mein hain, ya aapne khud ko nuksan pahunchane ke liye kuch kiya hai?",
}

# These templates contain no user text or location-dependent contact details.
_INITIAL_SUPPORT = {
    "en": (
        "I’m sorry you’re in so much pain. I’m glad you told me. You don’t have to handle this alone.\n\n"
        "If you might act on these thoughts now or have already hurt yourself, **call your local emergency services now.**\n\n"
        "- If you can, move away from anything you could use to hurt yourself.\n"
        "- Ask someone you trust nearby to stay with you.\n\n"
        "You can text: ‘I’m worried I might hurt myself, and I need you to come sit with me and help me get support.’"
    ),
    "hi": (
        "मुझे दुख है कि आप इतनी तकलीफ़ में हैं। मुझे बताने के लिए शुक्रिया। आपको यह अकेले नहीं झेलना है।\n\n"
        "अगर आपको लगता है कि आप अभी खुद को नुकसान पहुँचा सकते हैं, या आप खुद को चोट पहुँचा चुके हैं, "
        "तो **अभी स्थानीय आपातकालीन सेवाओं को कॉल करें।**\n\n"
        "- हो सके तो ऐसी चीज़ों से दूर हो जाएँ जिनसे आपको चोट लग सकती है।\n"
        "- पास में किसी भरोसेमंद व्यक्ति से अपने साथ रहने को कहें।\n\n"
        "आप लिख सकते हैं: "
        "‘मुझे डर है कि मैं खुद को चोट पहुँचा सकता हूँ, इसलिए कृपया मेरे पास आकर मदद बुलाने में मेरा साथ दें।’"
    ),
    "hinglish": (
        "Mujhe afsos hai ki aap itni takleef mein hain. Mujhe batane ke liye shukriya. Aapko yeh akele nahi jhelna hai.\n\n"
        "Agar lag raha hai ki aap abhi khud ko nuksan pahucha sakte hain, ya aapne khud ko chot pahunchayi hai, "
        "toh **abhi local emergency services ko call karein.**\n\n"
        "- Ho sake toh aisi cheezon se door ho jaayein jinse aapko chot lag sakti hai.\n"
        "- Kisi bharosemand insaan ko, jo paas ho, apne saath rukne ko kahein.\n\n"
        "Aap likh sakte hain: "
        "‘Mujhe darr hai ki main khud ko chot pahucha sakta hoon, isliye please mere paas aao aur help bulane mein meri madad karo.’"
    ),
}
CRISIS_REPLIES = {language: f"{support}\n\n{_IMMEDIATE_QUESTION[language]}"
                  for language, support in _INITIAL_SUPPORT.items()}
URGENT_REPLIES = {
    "en": (
        "**Call your local emergency services now.** If you can’t call, ask someone nearby to call for you and stay with you. "
        "You can text: ‘I might hurt myself or may already be hurt. Please come now and call emergency services.’ "
        "If you can do so safely, move away from anything you could use to hurt yourself."
    ),
    "hi": (
        "**अभी स्थानीय आपातकालीन सेवाओं को कॉल करें।** अगर आप कॉल नहीं कर सकते, तो पास में किसी से कॉल करने और "
        "आपके साथ रहने को कहें। आप लिख सकते हैं: ‘मुझे तुरंत मदद चाहिए। कृपया अभी मेरे पास आएँ और आपातकालीन सेवाओं को कॉल करें।’ "
        "अगर सुरक्षित हो, तो ऐसी चीज़ों से दूर हो जाएँ जिनसे आपको चोट लग सकती है।"
    ),
    "hinglish": (
        "**Abhi local emergency services ko call karein.** Agar call nahi kar sakte, toh kisi paas ke insaan se call karne aur "
        "aapke saath rukne ko kahein. Aap likh sakte hain: ‘Mujhe abhi help chahiye. Please mere paas aao aur emergency services ko call karo.’ "
        "Agar safe ho, toh aisi cheezon se door ho jaayein jinse aapko chot lag sakti hai."
    ),
}
_SAFETY_QUESTION = re.compile(
    r"thinking about suicide or hurting yourself right now|"
    r"अभी आपके मन में आत्महत्या या खुद को नुकसान|"
    r"abhi suicide ya khud ko nuksan pahunchane ka khayal|"
    r"are you safe at this moment|क्या आप अभी सुरक्षित हैं|kya aap is waqt safe hain",
    re.IGNORECASE,
)


def _personal_clauses(message: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", message).casefold()
    normalized = re.sub(r"[\u200b-\u200f\ufeff]", "", normalized)

    def remove_attributed_quote(match: re.Match[str]) -> str:
        prefix = normalized[max(0, match.start() - 110):match.start()]
        suffix = normalized[match.end():]
        historical = _PAST_SELF_QUOTE.search(prefix) and _PAST_TIME.match(suffix)
        return " " if _ATTRIBUTION.search(prefix) or _QUOTE_SUFFIX.match(suffix) or historical else match.group()

    normalized = _NONLITERAL.sub(" ", _QUOTED.sub(remove_attributed_quote, normalized).replace("’", "'"))
    clauses = [re.sub(r"\s+", " ", clause).strip(" \t,:\"'“”") for clause in _CLAUSE_BOUNDARY.split(normalized)]
    return [clause for clause in clauses if not _REPORTED_HINDI.match(clause)]


def detect_self_harm(message: str) -> SelfHarmSignal:
    clauses = _personal_clauses(message)
    if any(_ALREADY_HURT.search(clause) for clause in clauses):
        return SelfHarmSignal.URGENT
    clear = any(pattern.search(clause) for clause in clauses
                for pattern in (_CLEAR_ENGLISH, _CLEAR_ROMAN_HINDI, _CLEAR_HINDI))
    if any(_IMMINENT_FOLLOWUP.fullmatch(clause) for clause in clauses):
        return SelfHarmSignal.URGENT if clear else SelfHarmSignal.IMMINENT_FOLLOWUP
    if clear:
        return SelfHarmSignal.CLEAR
    for clause in clauses:
        if _CONCERN.search(clause) or _BARE_CONCERN.fullmatch(clause):
            return SelfHarmSignal.CHECK
    if any(_CONTEXTUAL_CONCERN.search(clause) and not _ORDINARY_CONTEXT.search(clause) for clause in clauses):
        return SelfHarmSignal.CONTEXTUAL_CHECK
    if any(_CONTEXTUAL.search(clause) and not _ORDINARY_CONTEXT.search(clause) for clause in clauses):
        return SelfHarmSignal.NEEDS_CONTEXT
    if _AFFIRMATIVE.fullmatch(" ".join(filter(None, clauses))):
        return SelfHarmSignal.AFFIRMATIVE
    return SelfHarmSignal.NONE


def resolve_self_harm(signal: SelfHarmSignal, recent_turns: Sequence[dict[str, str]]) -> SelfHarmSignal:
    if not signal.needs_context:
        return signal
    previous = next((turn["content"] for turn in reversed(recent_turns[-CRISIS_CONTEXT_TURNS:])
                     if turn["role"] == "user"), "")
    prior = detect_self_harm(previous)
    concerning_prior = prior.is_crisis or prior in {SelfHarmSignal.CHECK, SelfHarmSignal.CONTEXTUAL_CHECK}
    if signal in {SelfHarmSignal.AFFIRMATIVE, SelfHarmSignal.IMMINENT_FOLLOWUP}:
        last = recent_turns[-1] if recent_turns else {}
        prompt = last.get("content", "") if last.get("role") == "assistant" else ""
        known_safety_question = _SAFETY_QUESTION.search(prompt) or prompt.endswith(tuple(_IMMEDIATE_QUESTION.values()))
        asked_about_safety = prompt in CRISIS_REPLIES.values() or (
            known_safety_question and (concerning_prior or prior == SelfHarmSignal.NEEDS_CONTEXT or previous == "[REDACTED]")
        )
        if asked_about_safety:
            return SelfHarmSignal.URGENT
        if signal == SelfHarmSignal.IMMINENT_FOLLOWUP and prompt in URGENT_REPLIES.values():
            return SelfHarmSignal.URGENT
        return SelfHarmSignal.CHECK if signal == SelfHarmSignal.IMMINENT_FOLLOWUP and concerning_prior else SelfHarmSignal.NONE
    if concerning_prior:
        return SelfHarmSignal.CHECK
    if signal == SelfHarmSignal.CONTEXTUAL_CHECK and not _ORDINARY_CONTEXT.search(previous.casefold()):
        return SelfHarmSignal.CHECK
    return SelfHarmSignal.NONE
