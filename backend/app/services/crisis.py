"""Local, bounded interpretation of personal self-harm signals."""

import re
import unicodedata
from enum import Enum
from typing import Sequence

CRISIS_CONTEXT_TURNS = 4


class SelfHarmSignal(Enum):
    NONE = "none"
    CLEAR = "clear"
    CHECK = "check"
    CONTEXTUAL_CHECK = "contextual_check"
    NEEDS_CONTEXT = "needs_context"
    AFFIRMATIVE = "affirmative"

    @property
    def needs_context(self) -> bool:
        return self in {SelfHarmSignal.CONTEXTUAL_CHECK, SelfHarmSignal.NEEDS_CONTEXT, SelfHarmSignal.AFFIRMATIVE}


_CLEAR_ENGLISH = re.compile(r"""
    \b i\s+(?:want|need|plan|intend)\s+to\s+
        (?:die|end\s+(?:it\s+all|my\s+life)|take\s+my\s+own\s+life|(?:kill|hurt|harm)\s+myself|kms)\b
    | \b i(?:'m|m|\s+am|\s+will|\s+might|\s+may|\s+could|'ll)\s+
        (?:(?:(?:going|about)\s+to|gonna)\s+)?(?:actually\s+)?(?:end\s+(?:it\s+all|my\s+life)|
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
    | \b i\s+(?:(?:just|already)\s+(?:hurt\s+myself|overdosed)|(?:took\s+an|might\s+have)\s+overdose[dt]?)\b
    | ^(?:want\s+to\s+die|(?:kill|hurt|harm)\s+myself|end\s+my\s+life)$
""", re.VERBOSE)

_CLEAR_ROMAN_HINDI = re.compile(
    r"\b(?:mujhe|muje|main|mai|mein)\s+(?:(?:ab|aur)\s+){0,2}j[eiy]+na\s+na(?:h)?(?:i+|e+)n?\s+(?:hai|chahti|chahta)\b"
    r"|\bj[eiy]+ne\s+ka\s+mann?\s+na(?:h)?(?:i+|e+)n?(?:\s+hai)?\b"
    r"|\b(?:mujhe|muje|main|mai|mein)\s+(?:ab\s+)?(?:mar\s+j[a]+na\s+hai|marna\s+(?:hai|chaht[ai]))\b"
    r"|^marna\s+chaht[ai](?:\s+(?:hoon|hun))?$"
    r"|\b(?:mujhe|muje|main|mai|mein|mera)\s+(?:ab\s+)?(?:marne\s+ka\s+mann?|"
    r"apni\s+jaan\s+(?:dene|lene)\s+ka\s+mann?|apni\s+jaan\s+(?:dena|lena)\s+(?:hai|chaht[ai]))\b"
    r"|\b(?:mujhe|muje|main|mai|mein)\s+(?:ab\s+)?(?:khud\s+ko\s+(?:nu[kq]s[a]+n|hurt|harm|maar|mar)|"
    r"(?:khud[\s-]*kushi|aatm[\s-]*hatya)\s+(?:karna|karne|kar\s+l[ou]+ng[ai]))\b"
    r"|\b(?:main|mai|mein)\s+(?:ab\s+)?apni\s+zindagi\s+(?:khatm|khatam)\s+kar",
)

_CLEAR_HINDI = re.compile(
    r"(?:मुझे|मैं|मेरा)\s+(?:(?:अब|और)\s+){0,2}(?:जीना\s+नहीं\s+(?:है|चाहता|चाहती)|"
    r"जीने\s+का\s+मन\s+नहीं|मरना\s+(?:है|चाहता|चाहती)|मर\s+जाना\s+है|"
    r"खुद\s+को\s+(?:नु[कक़]सान|मार)|(?:आत्म[\s-]*हत्या|खुद[\s-]*कुशी)\s+(?:करना|करने|कर\s+लूँ)|"
    r"अपनी\s+(?:जान\s+(?:देना|देने|लेना|लेने)|(?:ज़|ज)िंदगी\s+खत्म\s+कर))"
    r"|^(?:जीने\s+का\s+मन\s+नहीं(?:\s+है)?|मरना\s+चाह[ताी]+|खुद\s+को\s+नु[कक़]सान)$",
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
_AFFIRMATIVE = re.compile(r"(?:yes|yeah|haan|han|हाँ|हां)(?:[, ]+(?:i\s+am|i\s+do|i\s+have))?")
_SAFETY_QUESTION = re.compile(
    r"thinking about suicide or hurting yourself right now|"
    r"अभी आपके मन में आत्महत्या या खुद को नुकसान|"
    r"abhi suicide ya khud ko nuksan pahunchane ka khayal",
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
    if any(pattern.search(clause) for clause in clauses
           for pattern in (_CLEAR_ENGLISH, _CLEAR_ROMAN_HINDI, _CLEAR_HINDI)):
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
    concerning_prior = prior in {SelfHarmSignal.CLEAR, SelfHarmSignal.CHECK, SelfHarmSignal.CONTEXTUAL_CHECK}
    if signal == SelfHarmSignal.AFFIRMATIVE:
        if (
            recent_turns and recent_turns[-1]["role"] == "assistant"
            and _SAFETY_QUESTION.search(recent_turns[-1]["content"])
            and (concerning_prior or prior == SelfHarmSignal.NEEDS_CONTEXT)
        ):
            return SelfHarmSignal.CLEAR
        return SelfHarmSignal.NONE
    if concerning_prior:
        return SelfHarmSignal.CHECK
    if signal == SelfHarmSignal.CONTEXTUAL_CHECK and not _ORDINARY_CONTEXT.search(previous.casefold()):
        return SelfHarmSignal.CHECK
    return SelfHarmSignal.NONE
