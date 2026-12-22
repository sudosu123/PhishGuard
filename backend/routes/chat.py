"""Chat API routes.

Endpoints:
- POST /chat            : stream an AI response (SSE)
- POST /clear           : clear messages in a chat (keeps the chat in the sidebar)
- GET  /chats           : list saved chats (newest first)
- POST /chats           : create an empty chat
- GET  /chats/{chat_id} : get one chat + its messages
- DELETE /chats/{chat_id}: delete a chat and its messages
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from backend.config import settings
from backend.services.history_store import (
    clear_messages,
    create_chat,
    delete_chat,
    get_chat,
    get_messages,
    list_chats,
    save_conversation,
)
from backend.services.llm_service import (
    LLMConfigurationError,
    LLMServiceError,
    stream_chat_reply,
)
from backend.services.url_inspector import format_findings_for_llm, inspect_urls

router = APIRouter()

# -----------------------------
# Secret / OTP guard (privacy)
# -----------------------------
# Conservative patterns: only match text that clearly looks like a secret,
# so ordinary sentences and math are left untouched.
_OTP_RE = re.compile(
    r"\b(?:otp|one[- ]time\s+(?:code|password|pin)|verification\s*code|security\s*code|passcode)\b"
    r"(?:\s+(?:is|was|=|:|#|-))?\s*[=:#\-]*\s*(?=[A-Za-z0-9]*\d)([A-Za-z0-9]{4,10})\b",
    re.IGNORECASE,
)
_PASSWORD_RE = re.compile(
    r"\b(?:password|passwd|pwd)\s*(?:is|=|:|#)\s*([^\s,;]{4,})",
    re.IGNORECASE,
)
_PIN_RE = re.compile(
    r"\b(?:pin|pin\s*code)\s*(?:is|=|:|#)?\s*(\d{4,6})\b",
    re.IGNORECASE,
)
_CVV_RE = re.compile(
    r"\b(?:cvv|cvc)\s*(?:is|=|:|#)?\s*(\d{3,4})\b",
    re.IGNORECASE,
)
_CARD_DIGITS_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def _luhn_valid(digits: str) -> bool:
    """Check whether a digit string looks like a real payment card number."""
    total = 0
    for i, ch in enumerate(digits[::-1]):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _redact_pattern(text: str, pattern: re.Pattern[str], label: str) -> tuple[str, bool]:
    """Replace only the secret capture group, keeping surrounding words."""
    changed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal changed
        start, end = match.span(1)
        relative_start = start - match.start()
        relative_end = end - match.start()
        changed = True
        return match.group(0)[:relative_start] + f"[REDACTED {label}]" + match.group(0)[relative_end:]

    return pattern.sub(_replace, text), changed


def _redact_card_numbers(text: str) -> tuple[str, bool]:
    """Redact digit sequences that pass the Luhn check (likely card numbers)."""
    changed = False

    def _replace(match: re.Match[str]) -> str:
        nonlocal changed
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_valid(digits):
            changed = True
            return "[REDACTED CARD]"
        return match.group(0)

    return _CARD_DIGITS_RE.sub(_replace, text), changed


def redact_secrets(text: str) -> tuple[str, bool]:
    """Return (redacted_text, was_redacted). Never logs the input."""
    cleaned = text or ""
    any_changed = False
    for pattern, label in (
        (_OTP_RE, "OTP"),
        (_PASSWORD_RE, "PASSWORD"),
        (_PIN_RE, "PIN"),
        (_CVV_RE, "CVV"),
    ):
        cleaned, changed = _redact_pattern(cleaned, pattern, label)
        any_changed = any_changed or changed
    cleaned, changed = _redact_card_numbers(cleaned)
    any_changed = any_changed or changed
    return cleaned, any_changed


# -----------------------------
# Request models
# -----------------------------
def _safe_id(value: str | None) -> str | None:
    """Allow simple UUID-like or alphanumeric ids only."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    safe = "".join(ch for ch in cleaned if ch.isalnum() or ch in "-_")
    return safe[:128] or None


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=settings.max_message_chars)

    @field_validator("content")
    @classmethod
    def strip_and_validate(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message content cannot be empty.")
        if len(cleaned) > settings.max_message_chars:
            raise ValueError(f"Message is too long (max {settings.max_message_chars} characters).")
        return cleaned


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=settings.max_message_chars)
    # Optional: client can send full history. If omitted, the server loads it
    # from SQLite using session_id (which is the chat id).
    history: list[Message] | None = None
    # Optional chat/session identifier for persistent history.
    session_id: str | None = Field(default=None, max_length=128)
    # Optional provider override: "auto" (default), "freeai", or "gemini".
    provider: str | None = Field(default="auto", max_length=20)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty.")
        if len(cleaned) > settings.max_message_chars:
            raise ValueError(f"Message is too long (max {settings.max_message_chars} characters).")
        return cleaned

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, value: str | None) -> str | None:
        return _safe_id(value)

    @field_validator("provider")
    @classmethod
    def validate_provider(cls, value: str | None) -> str:
        cleaned = (value or "auto").strip().lower()
        if cleaned not in {"auto", "freeai", "gemini"}:
            return "auto"
        return cleaned


class ClearRequest(BaseModel):
    session_id: str | None = Field(default=None, max_length=128)

    @field_validator("session_id")
    @classmethod
    def validate_session_id(cls, value: str | None) -> str | None:
        return _safe_id(value)


class CreateChatRequest(BaseModel):
    id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, max_length=120)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str | None) -> str | None:
        return _safe_id(value)


# -----------------------------
# Helpers
# -----------------------------
def _trim_history(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep only the most recent N messages to limit token usage."""
    limit = settings.max_history_messages
    if len(messages) <= limit:
        return messages
    return messages[-limit:]


def _history_to_dicts(history: list[Message] | None) -> list[dict[str, str]]:
    if not history:
        return []
    return [{"role": m.role, "content": m.content} for m in history]


def _sse(event: str, data: dict) -> str:
    """Format a Server-Sent Event."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# -----------------------------
# Persistent chat endpoints
# -----------------------------
@router.get("/chats")
async def list_chats_route():
    """List saved chats, most recently updated first."""
    return list_chats()


@router.post("/chats")
async def create_chat_route(payload: CreateChatRequest):
    """Create a new (empty) chat row."""
    chat_id = payload.id or f"c_{uuid.uuid4().hex[:16]}"
    title = (payload.title or "New conversation").strip()[:120] or "New conversation"
    return create_chat(chat_id, title)


@router.get("/chats/{chat_id}")
async def get_chat_route(chat_id: str):
    """Return a chat and its stored messages."""
    safe_id = _safe_id(chat_id)
    chat = get_chat(safe_id) if safe_id else None
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return {"chat": chat, "messages": get_messages(safe_id)}


@router.delete("/chats/{chat_id}")
async def delete_chat_route(chat_id: str):
    """Delete a chat and all its messages."""
    safe_id = _safe_id(chat_id)
    removed = delete_chat(safe_id) if safe_id else False
    if not removed:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return {"ok": True, "deleted": True, "chat_id": safe_id}


# -----------------------------
# Chat streaming
# -----------------------------
@router.post("/chat")
async def chat(request: Request, payload: ChatRequest) -> StreamingResponse:
    """Stream an AI reply as Server-Sent Events (SSE).

    Events:
    - meta:        {"session_id": "...", "provider": "..."}
    - link_report: {"findings": [{"url": "...", "flags": [...], "note": "..."}]}
    - notice:      {"message": "..."} (e.g. secret redaction warning)
    - chunk:       {"text": "..."} partial reply
    - done:        {"ok": true}
    - error:       {"message": "...", "type": "..."} on failure
    """

    client_history = _history_to_dicts(payload.history)
    session_id = payload.session_id

    # Load stored history if the client did not send its own.
    session_history = (
        get_messages(session_id)
        if session_id and not client_history
        else []
    )
    base_history = client_history if client_history else session_history

    # Redact secrets before anything is sent to an LLM provider.
    cleaned_message, redacted = redact_secrets(payload.message)
    if not base_history or base_history[-1].get("content") != cleaned_message or base_history[-1].get("role") != "user":
        base_history = [*base_history, {"role": "user", "content": cleaned_message}]
    base_history = _trim_history(base_history)

    # Ensure the chat row exists for saved conversations.
    if session_id:
        create_chat(session_id)

    # Deterministic URL checks (text-only, no live browsing).
    findings = inspect_urls(cleaned_message)
    link_context = format_findings_for_llm(findings)

    # Build the exact history given to the LLM: redact old messages too, and
    # append the link-inspection context to the latest user message.
    llm_history: list[dict[str, str]] = []
    for msg in base_history:
        safe_content, _ = redact_secrets(msg["content"])
        llm_history.append({"role": msg["role"], "content": safe_content})
    if link_context and llm_history and llm_history[-1]["role"] == "user":
        llm_history[-1] = {
            "role": "user",
            "content": llm_history[-1]["content"] + "\n\n" + link_context,
        }

    async def event_stream():
        full_reply: list[str] = []

        # Announce chat/session id and provider selection.
        yield _sse("meta", {"session_id": session_id, "provider": payload.provider})

        # Share objective URL findings with the UI.
        if findings:
            yield _sse("link_report", {"findings": findings})

        # Warn the user when secrets were removed before calling the AI.
        if redacted:
            yield _sse(
                "notice",
                {
                    "message": "Possible password/OTP was removed before analysis. Never share secrets with any AI tool."
                },
            )

        try:
            async for chunk in stream_chat_reply(llm_history, provider=payload.provider or "auto"):
                # Stop work if the client disconnected.
                if await request.is_disconnected():
                    return
                full_reply.append(chunk)
                yield _sse("chunk", {"text": chunk})

            reply_text = "".join(full_reply).strip()
            if not reply_text:
                yield _sse(
                    "error",
                    {
                        "message": "The AI returned an empty response. Try again, or switch the provider (Auto/FreeAI/Gemini).",
                        "type": "empty_response",
                    },
                )
                return

            # Persist the full conversation to SQLite (replaces stored messages
            # so client/server history never duplicates).
            if session_id:
                final_messages = _trim_history(
                    [*base_history, {"role": "assistant", "content": reply_text}]
                )
                save_conversation(session_id, final_messages)

            yield _sse("done", {"ok": True})

        except LLMConfigurationError as exc:
            yield _sse("error", {"message": str(exc), "type": "configuration"})
        except LLMServiceError as exc:
            yield _sse("error", {"message": str(exc), "type": "service"})
        except asyncio.CancelledError:
            # Client disconnected or server is shutting down.
            return
        except Exception:
            # Do not leak internal details or message content to the client.
            yield _sse("error", {"message": "An unexpected server error occurred. Please try again."})

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",  # helps when behind some proxies
    }
    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=headers)


@router.post("/clear")
async def clear_conversation(payload: ClearRequest):
    """Clear messages in a chat, keeping the chat itself in the sidebar."""
    if not payload.session_id:
        return JSONResponse({"ok": True, "message": "No chat to clear."})
    clear_messages(payload.session_id)
    return JSONResponse({"ok": True, "message": "Conversation cleared.", "session_id": payload.session_id})
