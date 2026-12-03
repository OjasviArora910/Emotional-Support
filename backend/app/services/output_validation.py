"""Validation for generated text before it is returned or persisted."""
import re

_EMAIL = re.compile(r"\b[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+\b", re.I)
_URL = re.compile(
    r"\b(?:https?://|www\.)[^\s<>]+|"
    r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?::\d+)?(?:/[^\s<>]*)?",
    re.I,
)
_HANDLE = re.compile(r"(?<![\w.+-])@[A-Z0-9_][A-Z0-9_.-]{0,63}\b", re.I)


def contains_blocked_contact_info(text: str) -> bool:
    """Return whether generated text contains a recognizable URL, email, or handle."""
    return bool(_EMAIL.search(text) or _URL.search(text) or _HANDLE.search(text))
