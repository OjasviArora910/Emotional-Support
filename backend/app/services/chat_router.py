"""Deterministic first-step routing for quick and signed-in chat."""
import re
from dataclasses import dataclass
from enum import Enum
from typing import Literal


ChatMode = Literal["quick", "account"]


class ChatAgent(str, Enum):
    INVALID_REQUEST = "Invalid Request"
    QUICK_CHAT = "Quick Chat"
    SIGNED_IN_CHAT = "Signed-in Chat"


class ChatReasonCode(str, Enum):
    AUTHENTICATION_REQUIRED = "authentication_required"
    CRISIS_RESPONSE = "crisis_response"
    OUT_OF_SCOPE_HOMEWORK = "out_of_scope_homework"
    OUT_OF_SCOPE_CODING = "out_of_scope_coding"
    SAVED_HISTORY_REQUIRED = "saved_history_required"
    QUICK_CHAT_SELECTED = "quick_chat_selected"
    SIGNED_IN_CHAT_SELECTED = "signed_in_chat_selected"


@dataclass(frozen=True)
class ChatDecision:
    selected_agent: ChatAgent
    reason_code: ChatReasonCode


OUT_OF_SCOPE_RESPONSE = (
    "I can't complete homework or write/debug code here. I can still talk through "
    "your study plans or how the assignment is affecting you."
)
SAVED_HISTORY_REQUIRED_RESPONSE = (
    "Quick Chat can't access your saved chats or account history. Switch to Saved "
    "Chat to continue from there."
)

_HOMEWORK_REQUEST = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
    r"(?:(?:help me\s+(?:with|do)|help with|do|solve|answer|complete|finish|"
    r"write|provide|give me)|i need help\s+(?:with|doing))\s+"
    r".{0,100}\b(?:homework|assignment|worksheet|problem set|exam questions?)\b"
    r".*$",
    re.IGNORECASE,
)
_MATH_TASK = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
    r"(?:solve|calculate|compute|evaluate|differentiate|integrate|factor|"
    r"simplify|derive|prove|answer)\s+.{0,100}\b"
    r"(?:math(?:s)?|algebra|calculus|equation|integral|derivative|expression|"
    r"polynomial|theorem|geometry|trigonometry)\b.*$",
    re.IGNORECASE,
)
_CODING_REQUEST = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
    r"(?:(?:help me\s+(?:write|build|create|implement|debug|fix)|write|generate|"
    r"create|build|implement|debug|fix|review|refactor|optimize|complete)\s+)"
    r".{0,100}\b(?:code|program|script|function|class|algorithm)\b.*$",
    re.IGNORECASE,
)
_SAVED_HISTORY_REQUEST = re.compile(
    r"\b(?:what|who|when|where|how)\s+do\s+you\s+(?:remember|recall|know)\b"
    r"|\bwhat(?:'s|\s+is|\s+was)\s+my\b"
    r"|\bwhat\s+did\s+i\s+(?:tell|say|mention)\b"
    r"|\b(?:last time|earlier chat|previous chat|saved chat|past conversation|"
    r"our old chat)\b",
    re.IGNORECASE,
)


def _out_of_scope_reason(message: str) -> ChatReasonCode | None:
    if _HOMEWORK_REQUEST.search(message) or _MATH_TASK.search(message):
        return ChatReasonCode.OUT_OF_SCOPE_HOMEWORK
    if _CODING_REQUEST.search(message):
        return ChatReasonCode.OUT_OF_SCOPE_CODING
    return None


def route_chat(
    *,
    mode: ChatMode,
    message: str,
    authenticated: bool,
    crisis: bool = False,
) -> ChatDecision:
    """Choose an agent from the selected mode and verified auth dependency result."""
    if mode == "account" and not authenticated:
        return ChatDecision(ChatAgent.INVALID_REQUEST, ChatReasonCode.AUTHENTICATION_REQUIRED)

    if crisis:
        agent = ChatAgent.SIGNED_IN_CHAT if mode == "account" else ChatAgent.QUICK_CHAT
        return ChatDecision(agent, ChatReasonCode.CRISIS_RESPONSE)

    out_of_scope = _out_of_scope_reason(message)
    if out_of_scope is not None:
        return ChatDecision(ChatAgent.INVALID_REQUEST, out_of_scope)

    if mode == "account":
        return ChatDecision(ChatAgent.SIGNED_IN_CHAT, ChatReasonCode.SIGNED_IN_CHAT_SELECTED)

    if _SAVED_HISTORY_REQUEST.search(message):
        return ChatDecision(ChatAgent.QUICK_CHAT, ChatReasonCode.SAVED_HISTORY_REQUIRED)

    return ChatDecision(ChatAgent.QUICK_CHAT, ChatReasonCode.QUICK_CHAT_SELECTED)
