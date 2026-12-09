"""Helpers for user-facing warning text."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

# Internal upstream endpoints / httpx "for url '...'" tails are audit detail, not
# analyst-facing copy. APIs that return warnings verbatim should pass through this
# sanitizer before serializing responses.
_URL_TAIL_RE = re.compile(r"\s*for url\s+['\"]?https?://[^'\"\s]+['\"]?", re.IGNORECASE)
_known_secrets: set[str] = set()
_SECRET_FIELD_RE = re.compile(
    r"""((?:api[_ -]?key|access[_ -]?code|token|authorization|password)["']?\s*[:=]\s*["']?(?:bearer\s+)?)[^"'\s&,;]+""",
    re.IGNORECASE,
)
_KEY_PREFIX_RE = re.compile(r"\b(?:sk-|sk-ant-|AIza)[A-Za-z0-9_-]{8,}")


def remember_secrets(values: Iterable[str]) -> None:
    _known_secrets.update(value for value in values if value and len(value) >= 4)


def redact_known_secrets(text: str) -> str:
    for secret in sorted(_known_secrets.copy(), key=len, reverse=True):
        text = text.replace(secret, "[已隐藏]")
    return _KEY_PREFIX_RE.sub("[已隐藏]", _SECRET_FIELD_RE.sub(r"\1[已隐藏]", text))


def redact_persisted_values(value: Any) -> Any:
    if isinstance(value, str):
        return redact_known_secrets(value)
    if isinstance(value, list):
        return [redact_persisted_values(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_persisted_values(item) for key, item in value.items()}
    return value


_BARE_URL_RE = re.compile(r"https?://\S+")


def humanize_warnings(warnings: list[str]) -> list[str]:
    """Strip raw upstream URLs out of provider warnings while keeping the lead text."""
    cleaned: list[str] = []
    for warning in warnings:
        # httpx renders "<msg> for url '<url>'\nFor more information check: <mdn>".
        # Keep the useful first line and strip endpoint details from it.
        text = redact_known_secrets(warning.split("\n", 1)[0])
        text = _URL_TAIL_RE.sub("", text)
        text = _BARE_URL_RE.sub("", text)
        text = re.sub(r"\s{2,}", " ", text).strip()
        if text:
            cleaned.append(text)
    return cleaned


def safe_error_text(exc: BaseException | str, *, limit: int | None = None) -> str:
    """Sanitize one exception/message into user-facing text — the ONLY home.

    The fallback when sanitization strips everything (an exception whose str()
    is a bare URL with no lead text) is the exception's type name, NEVER the
    raw text: a provider URL carries ``?apikey=…``, and "no prose survived the
    URL strip" is exactly the case where echoing the original would leak it.
    Five per-module copies of this helper once disagreed on that fallback —
    two returned the raw text — which is why they were consolidated here.
    """
    text = str(exc).strip()
    fallback = type(exc).__name__ if isinstance(exc, BaseException) else "unspecified error"
    if not text:
        return fallback
    cleaned = humanize_warnings([text])
    out = cleaned[0] if cleaned else fallback
    return out[:limit] if limit is not None else out
