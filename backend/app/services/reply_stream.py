"""Release a model reply to the browser one screened sentence at a time."""
import re
from contextvars import ContextVar
from typing import Callable

from app.services.output_validation import contains_blocked_contact_info
from app.services.pii import sanitize_text

# A sentence is complete only when whitespace follows it, so a URL or email
# address is never split at one of its dots and slipped past the screen.
_SENTENCE_END = re.compile(r"[.!?।](?=\s)|\n")


class ScreenedStream:
    """Collects model text and emits only complete sentences that pass the screen.

    The screen sees everything released so far, not just the new piece. If
    anything would be masked or withheld, streaming stops for good and the
    final, fully validated reply replaces what the browser has shown.
    """

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._text = ""
        self._released = 0
        self._stopped = False

    def feed(self, piece: str) -> None:
        if self._stopped or not piece:
            return
        self._text += piece
        end = 0
        for match in _SENTENCE_END.finditer(self._text, self._released):
            end = match.end()
        if end <= self._released:
            return
        candidate = self._text[:end]
        screened = sanitize_text(candidate)
        if screened.blocked or screened.value != candidate or contains_blocked_contact_info(candidate):
            self._stopped = True
            return
        self._emit(self._text[self._released:end])
        self._released = end


# Set only while serving a client that asked for a streamed reply.
active_reply_stream: ContextVar[ScreenedStream | None] = ContextVar("buddy_reply_stream", default=None)
