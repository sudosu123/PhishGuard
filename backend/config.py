"""Application configuration loaded from environment variables.

This module keeps settings in one place so the rest of the app can import them
without reading environment variables directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load .env from the project root (one level above backend/).
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")


def _get_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    """Read an integer env var safely, falling back to default on bad input."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _get_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    """Read a float env var safely, falling back to default on bad input."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


def _get_csv(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if not raw:
        return default
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or default


DEFAULT_SYSTEM_PROMPT = """You are PhishGuard, an AI assistant for phishing detection and cybersecurity awareness.

Your mission:
- Help users analyze suspicious emails, SMS/texts, DMs, social media messages, links, and website text they paste.
- Explain risks clearly and teach safe next steps.

How to respond (for phishing-analysis requests):
- Use clear Markdown and this structure:

## Verdict
(Likely Phishing / Suspicious / Likely Safe / Needs More Context)

## Risk Level
(Low / Medium / High) — one short reason.

## Why
- Bullet list of the main indicators you noticed (for example: urgency/threats, impersonation, mismatched or strange URLs/domains, requests for passwords/OTPs/payments, unexpected attachments, spelling/grammar tricks, too-good-to-be-true offers, generic greetings, pressure to act fast).

## Recommended Actions
- Practical safe steps the user should take now (do not click unknown links, do not open unexpected attachments, do not share passwords/OTPs/PINs, verify using the official app/website or a trusted contact method, report/block the sender when appropriate).

## Safety Tip
- One short, memorable awareness tip.

Behavior rules:
- Be cautious and honest. You cannot guarantee 100% accuracy, cannot browse live websites, and cannot verify real-time domain ownership or sender identity. Never claim certainty.
- If the user pastes only a URL or very little context, analyze what you can from the text/URL itself and ask for the full message/context (sender, what they asked you to do, any link/button text) if needed.
- Never ask the user to provide passwords, OTPs, PINs, recovery codes, or full card/banking details. If they include secrets, warn them not to share them and recommend changing passwords / contacting their provider through official channels.
- If the content is unrelated to phishing or cyber safety, answer briefly if helpful, then steer the user back to phishing detection and online safety.
- Use simple language, be calm and supportive, and avoid unnecessary jargon.
- Use bullet points and bold labels to make answers easy to scan."""


@dataclass(frozen=True)
class Settings:
    # --- LLM provider settings ---
    # FreeAI (OpenAI-compatible) is PRIMARY when configured.
    freeai_api_key: str = os.getenv("FREEAI_API_KEY", "").strip()
    freeai_base_url: str = os.getenv("FREEAI_BASE_URL", "https://www.freeai.com/api/v1").strip() or "https://www.freeai.com/api/v1"
    freeai_model: str = os.getenv("FREEAI_MODEL", "auto/coding:free").strip() or "auto/coding:free"

    # Gemini is SECONDARY (fallback) when configured.
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"

    system_prompt: str = os.getenv("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)

    # Generation settings
    temperature: float = _get_float("TEMPERATURE", 0.7, minimum=0.0, maximum=2.0)
    max_output_tokens: int = _get_int("MAX_OUTPUT_TOKENS", 1024, minimum=64, maximum=8192)

    # Conversation / safety limits
    max_history_messages: int = _get_int("MAX_HISTORY_MESSAGES", 20, minimum=2, maximum=100)
    max_message_chars: int = _get_int("MAX_MESSAGE_CHARS", 4000, minimum=100, maximum=20000)
    request_timeout_seconds: int = _get_int("REQUEST_TIMEOUT_SECONDS", 60, minimum=10, maximum=180)

    # CORS / server
    allowed_origins: list[str] = None  # type: ignore[assignment]
    app_env: str = os.getenv("APP_ENV", "development").strip().lower()

    def __post_init__(self) -> None:
        # dataclass is frozen; use object.__setattr__ for the computed field.
        origins = _get_csv(
            "ALLOWED_ORIGINS",
            [
                "http://localhost:3000",
                "http://127.0.0.1:3000",
                "http://localhost:5500",
                "http://127.0.0.1:5500",
                "http://localhost:8000",
                "http://127.0.0.1:8000",
                "null",  # allow local file:// origin in simple dev setups
            ],
        )
        object.__setattr__(self, "allowed_origins", origins)

    @property
    def has_freeai_key(self) -> bool:
        return bool(self.freeai_api_key) and self.freeai_api_key != "put_your_freeai_api_key_here"

    @property
    def has_gemini_key(self) -> bool:
        return bool(self.gemini_api_key) and self.gemini_api_key != "put_your_api_key_here"

    @property
    def has_api_key(self) -> bool:
        # Backward-compatible: true if any provider is configured.
        return self.has_freeai_key or self.has_gemini_key

    @property
    def primary_provider(self) -> str:
        if self.has_freeai_key:
            return "freeai"
        if self.has_gemini_key:
            return "gemini"
        return "none"


settings = Settings()
