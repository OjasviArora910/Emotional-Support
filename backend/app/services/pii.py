"""Local, deterministic PII policy for free-text fields."""
from dataclasses import dataclass
import re
import unicodedata

import phonenumbers

_EMAIL = re.compile(r"\b[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+\b", re.I)
_AADHAAR_LABEL = re.compile(r"(?:aadhaar|aadhar|uid|आधार)[^\d०-९]{0,20}[2-9]\d(?:[ -]?\d){10}", re.I)
_SSN_LABEL = re.compile(r"(?:ssn|social security(?: number)?)[^\d]{0,16}\d{3}[- ]\d{2}[- ]\d{4}", re.I)
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)
_CREDENTIAL_LABEL = re.compile(r"\b(?:password|passcode|secret|api[\s_-]*key|access[\s_-]*token|refresh[\s_-]*token|otp)\s*(?:is|:|=)\s*\S+", re.I)
_SECRET_TOKEN = re.compile(r"\b(?:AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[0-9A-Za-z]{20,}|xox[baprs]-[0-9A-Za-z-]{15,}|sk-[0-9A-Za-z_-]{20,})\b")
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
_AUDIT_PERSON_SEQUENCE = re.compile(r"\b(?:[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?\s+){1,2}[A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?\b")
_AUDIT_SINGLE_NAME = re.compile(r"(?i)\b(?:name\s*(?:is|:)\s*)([A-Z][a-z]+)\b")
_DIGIT_TRANSLATION = str.maketrans("०१२३४५६७८९", "0123456789")


@dataclass(frozen=True)
class SanitizedText:
    value: str
    blocked: bool


def _ascii_digits(value: str) -> str:
    return "".join(str(unicodedata.digit(char)) if char.isdigit() else char for char in value)


def _luhn(number: str) -> bool:
    digits = [int(char) for char in number if char.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    checksum = 0
    parity = len(digits) % 2
    for index, digit in enumerate(digits):
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def _has_high_risk_identifier(value: str) -> bool:
    normalized = _ascii_digits(value)
    if _AADHAAR_LABEL.search(normalized) or _SSN_LABEL.search(normalized) or _PAN.search(normalized):
        return True
    if _CREDENTIAL_LABEL.search(normalized) or _SECRET_TOKEN.search(normalized) or _PRIVATE_KEY.search(normalized):
        return True
    for match in re.finditer(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)", normalized):
        if _luhn(match.group()):
            return True
    return False


def _phone_spans(value: str) -> list[tuple[int, int]]:
    normalized = _ascii_digits(value)
    spans = []
    for match in phonenumbers.PhoneNumberMatcher(normalized, "IN", leniency=phonenumbers.Leniency.POSSIBLE):
        if phonenumbers.is_possible_number(match.number):
            spans.append((match.start, match.end))
    return spans


def sanitize_text(value: str) -> SanitizedText:
    """Mask email/phone values; reject text containing selected identifiers or secrets."""
    normalized = _ascii_digits(value)
    if _has_high_risk_identifier(normalized):
        return SanitizedText("[REDACTED]", True)

    email_spans = [(match.start(), match.end()) for match in _EMAIL.finditer(normalized)]
    spans: list[tuple[int, int, str]] = [(start, end, "[EMAIL]") for start, end in email_spans]
    spans.extend(
        (start, end, "[PHONE]")
        for start, end in _phone_spans(normalized)
        if not any(start < email_end and end > email_start for email_start, email_end in email_spans)
    )
    sanitized = value
    for start, end, marker in sorted(spans, reverse=True):
        sanitized = sanitized[:start] + marker + sanitized[end:]
    return SanitizedText(sanitized, False)


def sanitize_audit_summary(value: str, known_names: tuple[str, ...] = ()) -> str:
    """Keep short summaries free of profile names and obvious proper-name sequences."""
    result = sanitize_text(value)
    if result.blocked:
        return "Sensitive content omitted"
    summary = result.value
    names = sorted((name.strip() for name in known_names if name and name.strip()), key=len, reverse=True)
    for name in names:
        summary = re.sub(re.escape(name), "[PERSON]", summary, flags=re.I)
    summary = _AUDIT_PERSON_SEQUENCE.sub("[PERSON]", summary)
    summary = _AUDIT_SINGLE_NAME.sub("name: [PERSON]", summary)
    return summary[:180]
