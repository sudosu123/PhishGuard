"""LLM integration with provider priority.

Priority order:
1) FreeAI (OpenAI-compatible) when FREEAI_API_KEY is configured
2) Gemini when GEMINI_API_KEY is configured (fallback)

This module is the only place that talks to LLM SDKs. The rest of the app
calls stream_chat_reply(), which makes it easier to add providers later.
"""

from __future__ import annotations

import asyncio
from typing import AsyncGenerator

from google import genai
from google.genai import types
from openai import AsyncOpenAI

from backend.config import settings


class LLMConfigurationError(RuntimeError):
    """Raised when no LLM provider is configured correctly."""


class LLMServiceError(RuntimeError):
    """Raised when a provider returns an error or unexpected response."""


def _normalize_history(history: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep only valid user/assistant messages with non-empty content."""
    cleaned: list[dict[str, str]] = []
    for msg in history:
        role = (msg.get("role") or "").strip().lower()
        content = (msg.get("content") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        cleaned.append({"role": role, "content": content})
    return cleaned


# -----------------------------
# FreeAI (OpenAI-compatible)
# -----------------------------

def _build_freeai_client() -> AsyncOpenAI:
    if not settings.has_freeai_key:
        raise LLMConfigurationError("FREEAI_API_KEY is missing.")
    return AsyncOpenAI(
        api_key=settings.freeai_api_key,
        base_url=settings.freeai_base_url,
        timeout=settings.request_timeout_seconds,
    )


def _to_openai_messages(history: list[dict[str, str]]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [
        {"role": "system", "content": settings.system_prompt}
    ]
    for msg in history:
        messages.append({"role": msg["role"], "content": msg["content"]})
    return messages


def _openai_text_content(content: object) -> str:
    """Extract text from string or structured OpenAI-compatible content."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""

    text_parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            text = part
        elif isinstance(part, dict):
            text = part.get("text")
        else:
            text = getattr(part, "text", None)
        if isinstance(text, str):
            text_parts.append(text)
    return "".join(text_parts)


async def _stream_freeai_reply(history: list[dict[str, str]]) -> AsyncGenerator[str, None]:
    client = _build_freeai_client()
    messages = _to_openai_messages(history)
    request_options = {
        "model": settings.freeai_model,
        "messages": messages,
        "temperature": settings.temperature,
        "max_tokens": settings.max_output_tokens,
    }

    try:
        stream = await client.chat.completions.create(**request_options, stream=True)

        received_text = False
        async for chunk in stream:
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            text = _openai_text_content(getattr(delta, "content", None)) if delta else ""
            if text:
                received_text = True
                yield text

        if not received_text:
            # Some routes can spend a small output budget on reasoning without
            # returning visible text. Retry once without streaming and with room
            # for a user-facing answer.
            response_options = {
                **request_options,
                "max_tokens": max(settings.max_output_tokens, 4096),
            }
            response = await client.chat.completions.create(**response_options, stream=False)
            choices = getattr(response, "choices", None) or []
            if choices:
                message = getattr(choices[0], "message", None)
                text = _openai_text_content(getattr(message, "content", None)) if message else ""
                if text:
                    yield text

    except LLMConfigurationError:
        raise
    except Exception as exc:
        message = str(exc)
        lower = message.lower()

        if "api key" in lower or "unauthorized" in lower or "401" in lower or "forbidden" in lower or "403" in lower:
            raise LLMConfigurationError(
                "The FreeAI API key is invalid or missing permission. Check FREEAI_API_KEY in your .env file."
            ) from exc
        if "rate" in lower or "quota" in lower or "429" in lower:
            raise LLMServiceError(
                "FreeAI rate limit/quota was reached. Please wait a moment and try again."
            ) from exc
        if "timeout" in lower or "timed out" in lower:
            raise LLMServiceError("FreeAI took too long to respond. Please try again.") from exc
        if "connection" in lower or "unavailable" in lower or "503" in lower or "502" in lower or "dns" in lower:
            raise LLMServiceError(
                "FreeAI is temporarily unavailable or could not be reached. Please try again."
            ) from exc

        safe_hint = message[:180].strip() if message else "Unknown error."
        raise LLMServiceError(f"FreeAI error: {safe_hint}") from exc
    finally:
        # Close the underlying HTTP client to avoid leaking connections.
        try:
            await client.close()
        except Exception:
            pass


# -----------------------------
# Gemini (fallback)
# -----------------------------

def _build_gemini_client() -> genai.Client:
    if not settings.has_gemini_key:
        raise LLMConfigurationError(
            "GEMINI_API_KEY is missing. Add your key to the .env file and restart the server."
        )
    return genai.Client(api_key=settings.gemini_api_key)


def _to_gemini_contents(history: list[dict[str, str]]) -> list[types.Content]:
    """Convert our internal message format to Gemini's Content format."""
    contents: list[types.Content] = []
    for msg in history:
        role = "model" if msg["role"] == "assistant" else "user"
        text = (msg.get("content") or "").strip()
        if not text:
            continue
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))
    return contents


async def _stream_gemini_reply(history: list[dict[str, str]]) -> AsyncGenerator[str, None]:
    client = _build_gemini_client()
    contents = _to_gemini_contents(history)
    if not contents:
        raise LLMServiceError("No valid messages to send to the model.")

    config = types.GenerateContentConfig(
        system_instruction=settings.system_prompt,
        temperature=settings.temperature,
        max_output_tokens=settings.max_output_tokens,
    )

    try:
        stream = await asyncio.wait_for(
            client.aio.models.generate_content_stream(
                model=settings.gemini_model,
                contents=contents,
                config=config,
            ),
            timeout=settings.request_timeout_seconds,
        )

        async for chunk in stream:
            text = getattr(chunk, "text", None)
            if text:
                yield text

    except asyncio.TimeoutError as exc:
        raise LLMServiceError(
            f"The Gemini request timed out after {settings.request_timeout_seconds} seconds. Please try again."
        ) from exc
    except LLMConfigurationError:
        raise
    except Exception as exc:
        message = str(exc)
        lower = message.lower()

        if "api key" in lower or "api_key" in lower or "unauth" in lower or "permission" in lower:
            raise LLMConfigurationError(
                "The Gemini API key is invalid or missing permission. Check GEMINI_API_KEY in your .env file."
            ) from exc
        if "quota" in lower or "rate" in lower or "429" in lower or "resource_exhausted" in lower:
            raise LLMServiceError(
                "Gemini rate limit or quota was reached. Please wait a moment and try again."
            ) from exc
        if "timeout" in lower or "timed out" in lower:
            raise LLMServiceError("Gemini took too long to respond. Please try again.") from exc
        if "unavailable" in lower or "503" in lower or "high demand" in lower:
            raise LLMServiceError(
                "The selected Gemini model is temporarily unavailable or overloaded. "
                "Try again in a moment, or change GEMINI_MODEL in your .env and restart the backend."
            ) from exc
        if "not found" in lower or "404" in lower:
            raise LLMServiceError(
                "The selected Gemini model was not found or is not available for your API key. "
                "Update GEMINI_MODEL in your .env to a model available in your Google AI Studio project, then restart the backend."
            ) from exc
        if "connection" in lower or "network" in lower or "dns" in lower:
            raise LLMServiceError(
                "Gemini could not be reached. Please check your internet connection and try again."
            ) from exc

        safe_hint = message[:180].strip() if message else "Unknown error."
        raise LLMServiceError(f"Gemini error: {safe_hint}") from exc


# -----------------------------
# Public API
# -----------------------------

async def _stream_provider_once(name: str, history: list[dict[str, str]]) -> AsyncGenerator[str, None]:
    """Yield chunks from the named provider."""
    if name == "freeai":
        async for chunk in _stream_freeai_reply(history):
            if chunk:
                yield chunk
        return
    if name == "gemini":
        async for chunk in _stream_gemini_reply(history):
            if chunk:
                yield chunk
        return
    raise LLMServiceError(f"Unknown provider '{name}'.")


_PROVIDER_LABEL = {"freeai": "FreeAI", "gemini": "Gemini"}


def _provider_label(name: str) -> str:
    return _PROVIDER_LABEL.get(name.lower(), name.capitalize())


async def _try_provider(name: str, history: list[dict[str, str]], *, retries: int = 0) -> AsyncGenerator[str, None]:
    """Try a provider, optionally retrying when it fails before emitting text.

    Retries are only used for transient/empty failures (never for config/auth errors).
    This protects against intermittent 'empty response' provider behavior.
    """
    attempts = max(1, retries + 1)
    last_error: Exception | None = None
    label = _provider_label(name)

    for attempt in range(attempts):
        any_text = False
        try:
            async for chunk in _stream_provider_once(name, history):
                any_text = True
                yield chunk
            if any_text:
                return
            last_error = LLMServiceError(f"{label} returned an empty response.")
        except LLMConfigurationError:
            raise
        except LLMServiceError as exc:
            if any_text:
                raise
            last_error = exc
        except Exception as exc:
            if any_text:
                raise LLMServiceError(f"{label} stream interrupted: {str(exc)[:150]}") from exc
            last_error = LLMServiceError(f"{label} error: {str(exc)[:150]}")

        # Only retry when nothing was sent and it wasn't a config/auth error.
        if attempt < attempts - 1:
            await asyncio.sleep(0.4 * (attempt + 1))
            continue
        break

    if last_error is not None:
        raise last_error
    raise LLMServiceError(f"{label} returned an empty response.")


async def stream_chat_reply(history: list[dict[str, str]], provider: str = "auto") -> AsyncGenerator[str, None]:
    """Stream a reply using the selected provider.

    provider options:
      - "auto"   : use FreeAI first, fall back to Gemini if FreeAI fails before streaming starts
      - "freeai" : use FreeAI only
      - "gemini" : use Gemini only
    """
    cleaned = _normalize_history(history)
    if not cleaned:
        raise LLMServiceError("No valid messages to send to the model.")

    choice = (provider or "auto").strip().lower()
    if choice not in {"auto", "freeai", "gemini"}:
        choice = "auto"

    has_freeai = settings.has_freeai_key
    has_gemini = settings.has_gemini_key

    if not has_freeai and not has_gemini:
        raise LLMConfigurationError(
            "No AI provider is configured. Add FREEAI_API_KEY or GEMINI_API_KEY to your .env file and restart the server."
        )

    # Explicit provider selection.
    if choice == "freeai":
        if not has_freeai:
            raise LLMConfigurationError(
                "FreeAI is not configured. Add FREEAI_API_KEY to your .env file, or switch provider to Gemini."
            )
        any_text = False
        try:
            async for chunk in _try_provider("freeai", cleaned, retries=1):
                any_text = True
                yield chunk
            if not any_text:
                raise LLMServiceError("FreeAI returned an empty response. Please try again, or switch provider to Gemini.")
        except LLMConfigurationError:
            raise
        except LLMServiceError:
            raise
        return

    if choice == "gemini":
        if not has_gemini:
            raise LLMConfigurationError(
                "Gemini is not configured. Add GEMINI_API_KEY to your .env file, or switch provider to FreeAI."
            )
        any_text = False
        try:
            async for chunk in _try_provider("gemini", cleaned, retries=0):
                any_text = True
                yield chunk
            if not any_text:
                raise LLMServiceError("Gemini returned an empty response. Please try again, or switch provider to FreeAI.")
        except LLMConfigurationError:
            raise
        except LLMServiceError:
            raise
        return

    # Auto mode: FreeAI primary, Gemini fallback.
    errors: list[str] = []

    if has_freeai:
        any_text = False
        try:
            async for chunk in _try_provider("freeai", cleaned, retries=1):
                any_text = True
                yield chunk
            if any_text:
                return
        except LLMConfigurationError as exc:
            if any_text:
                raise LLMServiceError(f"FreeAI stream interrupted: {exc}") from exc
            errors.append(str(exc))
            if not has_gemini:
                raise
        except LLMServiceError as exc:
            if any_text:
                raise
            errors.append(str(exc))
        except Exception as exc:
            if any_text:
                raise LLMServiceError(f"FreeAI stream interrupted: {str(exc)[:150]}") from exc
            errors.append(f"FreeAI error: {str(exc)[:150]}")

    if has_gemini:
        any_text = False
        try:
            async for chunk in _try_provider("gemini", cleaned, retries=0):
                any_text = True
                yield chunk
            if any_text:
                return
        except LLMConfigurationError as exc:
            if any_text:
                raise LLMServiceError(f"Gemini stream interrupted: {exc}") from exc
            errors.append(str(exc))
            # If Gemini is the only configured provider, surface config error directly.
            if not has_freeai:
                raise
        except LLMServiceError as exc:
            if any_text:
                raise
            errors.append(str(exc))
        except Exception as exc:
            if any_text:
                raise LLMServiceError(f"Gemini stream interrupted: {str(exc)[:150]}") from exc
            errors.append(f"Gemini error: {str(exc)[:150]}")

    if errors:
        unique_errors = list(dict.fromkeys(e.strip() for e in errors if e and e.strip()))

        # Actionable guidance for the common "invalid Gemini key + FreeAI empty" case.
        if has_freeai and has_gemini and any("gemini api key is invalid" in e.lower() or "missing permission" in e.lower() for e in unique_errors):
            freeai_only_issue = [e for e in unique_errors if "gemini" not in e.lower()]
            if freeai_only_issue:
                raise LLMServiceError(
                    "FreeAI did not return a usable response, and Gemini is misconfigured. "
                    f"FreeAI: {freeai_only_issue[0]} "
                    "Fix GEMINI_API_KEY in .env (or set a valid Gemini model/key), restart the backend, then try Auto again. "
                    "You can also switch provider to FreeAI only."
                )

        if len(unique_errors) == 1:
            raise LLMServiceError(unique_errors[0])
        if unique_errors:
            raise LLMServiceError("Auto mode could not get a response. " + " | ".join(unique_errors[:2]))

    raise LLMServiceError("No AI provider was able to generate a response. Please try again or switch provider.")