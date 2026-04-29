from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any

import httpx
from google import genai
from google.genai import types

LOGGER = logging.getLogger(__name__)

RATE_LIMIT_LOCK = Lock()
LAST_CALL_TIME_BY_PROVIDER: dict[str, float] = {}
CONFIGURED_GEMINI_API_KEY = ""
CONFIGURED_GEMINI_CLIENT: genai.Client | None = None
COOLDOWN_UNTIL: datetime | None = None
MODEL_COOLDOWNS: dict[str, datetime] = {}

DEFAULT_MODEL_CHAIN = [
    "gemini:gemini-2.5-flash-lite",
    "gemini:gemini-2.5-flash",
    "gemini:gemini-flash-latest",
]
PROVIDER_CALL_INTERVALS = {
    "gemini": 60.0 / 15.0,
    "groq": 0.0,
}
SUPPORTED_PROVIDERS = {"gemini", "groq"}


class LLMError(RuntimeError):
    """Base error for local LLM integration."""


class LLMConfigurationError(LLMError):
    """Raised when the LLM is not configured."""


class LLMCooldownError(LLMError):
    """Raised when the LLM is cooling down after a quota/rate-limit response."""

    def __init__(self, message: str, *, retry_at: datetime | None = None, retry_after_seconds: int | None = None) -> None:
        super().__init__(message)
        self.retry_at = retry_at
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class ModelCandidate:
    provider: str
    model_name: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model_name}"


def _gemini_api_key() -> str:
    return (os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")).strip()


def _groq_api_key() -> str:
    return os.getenv("GROQ_API_KEY", "").strip()


def _provider_api_key(provider: str) -> str:
    if provider == "gemini":
        return _gemini_api_key()
    if provider == "groq":
        return _groq_api_key()
    return ""


def _provider_label(provider: str) -> str:
    return provider.capitalize()


def _format_retry_message(retry_at: datetime | None) -> str:
    if retry_at is None:
        return "AI generation is currently in cooldown. Please wait a few minutes and try again."
    local_time = retry_at.astimezone().strftime("%I:%M:%S %p")
    return f"AI generation is currently in cooldown and will resume after {local_time}. Please try again then."


def _parse_retry_after_seconds(message: str, retry_after_header: str | None = None) -> int | None:
    if retry_after_header:
        try:
            return max(1, math.ceil(float(retry_after_header.strip())))
        except ValueError:
            pass
    match = re.search(r"Please retry in ([0-9.]+)s", message or "", flags=re.IGNORECASE)
    if not match:
        return None
    return max(1, math.ceil(float(match.group(1))))


def _looks_like_temporary_provider_error(message: str) -> bool:
    lowered = (message or "").lower()
    return any(
        token in lowered
        for token in (
            "429",
            "503",
            "quota",
            "rate limit",
            "resource_exhausted",
            "exceeded your current quota",
            "retry in ",
            "high demand",
            "temporarily unavailable",
            "service unavailable",
            "unavailable",
            "overloaded",
        )
    )


def _raise_cooldown(message: str, retry_after_seconds: int | None = None) -> None:
    global COOLDOWN_UNTIL
    retry_at = None
    if retry_after_seconds:
        retry_at = datetime.now(UTC) + timedelta(seconds=retry_after_seconds)
        COOLDOWN_UNTIL = retry_at
    raise LLMCooldownError(
        _format_retry_message(retry_at),
        retry_at=retry_at,
        retry_after_seconds=retry_after_seconds,
    )


def _refresh_global_cooldown(now: datetime | None = None) -> datetime | None:
    global COOLDOWN_UNTIL
    current = now or datetime.now(UTC)
    active = [retry_at for retry_at in MODEL_COOLDOWNS.values() if retry_at and retry_at > current]
    COOLDOWN_UNTIL = min(active) if active else None
    return COOLDOWN_UNTIL


def _parse_model_candidate(value: str) -> ModelCandidate:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("Model candidate cannot be blank.")
    provider, model_name = ("gemini", raw)
    if ":" in raw:
        prefix, suffix = raw.split(":", 1)
        normalized_prefix = prefix.strip().lower()
        if normalized_prefix in SUPPORTED_PROVIDERS and suffix.strip():
            provider, model_name = normalized_prefix, suffix.strip()
    return ModelCandidate(provider=provider, model_name=model_name.strip())


def _normalize_models(model: str | list[str] | tuple[str, ...] | None) -> list[ModelCandidate]:
    if model is None:
        raw_models = DEFAULT_MODEL_CHAIN
    elif isinstance(model, str):
        raw_models = [model]
    else:
        raw_models = [str(item).strip() for item in model if str(item).strip()]
    models = [_parse_model_candidate(item) for item in raw_models if str(item).strip()]
    return models or [_parse_model_candidate(item) for item in DEFAULT_MODEL_CHAIN]


def _model_available(candidate: ModelCandidate, now: datetime) -> bool:
    retry_at = MODEL_COOLDOWNS.get(candidate.key)
    return not retry_at or now >= retry_at


def _remember_model_cooldown(candidate: ModelCandidate, retry_after_seconds: int | None) -> datetime | None:
    if not retry_after_seconds:
        return None
    retry_at = datetime.now(UTC) + timedelta(seconds=retry_after_seconds)
    MODEL_COOLDOWNS[candidate.key] = retry_at
    _refresh_global_cooldown()
    return retry_at


def _ensure_provider_configured(provider: str) -> None:
    if provider == "gemini":
        _gemini_client()
        return
    if _provider_api_key(provider):
        return
    if provider == "groq":
        raise LLMConfigurationError("Add GROQ_API_KEY to the local .env file to enable the Groq fallback provider.")
    raise LLMConfigurationError(f"Unsupported LLM provider '{provider}'.")


def _gemini_client() -> genai.Client:
    global CONFIGURED_GEMINI_API_KEY, CONFIGURED_GEMINI_CLIENT
    api_key = _gemini_api_key()
    if not api_key:
        raise LLMConfigurationError("Add GEMINI_API_KEY to the local .env file and restart the app.")
    if api_key != CONFIGURED_GEMINI_API_KEY:
        CONFIGURED_GEMINI_CLIENT = genai.Client(api_key=api_key)
        CONFIGURED_GEMINI_API_KEY = api_key
    if CONFIGURED_GEMINI_CLIENT is None:
        raise LLMConfigurationError("Add GEMINI_API_KEY to the local .env file and restart the app.")
    return CONFIGURED_GEMINI_CLIENT


def _response_text(response: Any) -> str:
    text = getattr(response, "text", "") or ""
    return str(text).strip()


def _wait_for_rate_limit(provider: str) -> None:
    interval = PROVIDER_CALL_INTERVALS.get(provider, 0.0)
    if interval <= 0:
        return
    with RATE_LIMIT_LOCK:
        now = time.time()
        elapsed = now - LAST_CALL_TIME_BY_PROVIDER.get(provider, 0.0)
        if elapsed < interval:
            sleep_time = interval - elapsed
            LOGGER.info("Rate limiting %s API: sleeping for %.2fs", _provider_label(provider), sleep_time)
            time.sleep(sleep_time)
        LAST_CALL_TIME_BY_PROVIDER[provider] = time.time()


def _call_gemini(
    candidate: ModelCandidate,
    prompt: str,
    *,
    system_instruction: str | None = None,
    **kwargs,
) -> tuple[str, dict[str, str | int | None]]:
    client = _gemini_client()
    config = types.GenerateContentConfig(system_instruction=system_instruction, **kwargs)
    response = client.models.generate_content(
        model=candidate.model_name,
        contents=prompt,
        config=config,
    )
    return _response_text(response), {
        "provider": candidate.provider,
        "model": candidate.key,
        "model_name": candidate.model_name,
    }


def _groq_payload(
    candidate: ModelCandidate,
    prompt: str,
    *,
    system_instruction: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    messages: list[dict[str, str]] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    messages.append({"role": "user", "content": prompt})
    payload: dict[str, Any] = {
        "model": candidate.model_name,
        "messages": messages,
    }
    if kwargs.get("temperature") is not None:
        payload["temperature"] = kwargs["temperature"]
    if kwargs.get("top_p") is not None:
        payload["top_p"] = kwargs["top_p"]
    if kwargs.get("max_output_tokens") is not None:
        payload["max_completion_tokens"] = kwargs["max_output_tokens"]
    if kwargs.get("response_mime_type") == "application/json":
        payload["response_format"] = {"type": "json_object"}
    return payload


def _call_groq(
    candidate: ModelCandidate,
    prompt: str,
    *,
    system_instruction: str | None = None,
    **kwargs,
) -> tuple[str, dict[str, str | int | None]]:
    api_key = _groq_api_key()
    if not api_key:
        raise LLMConfigurationError("Add GROQ_API_KEY to the local .env file to enable the Groq fallback provider.")
    response = httpx.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=_groq_payload(candidate, prompt, system_instruction=system_instruction, **kwargs),
        timeout=45.0,
    )
    if response.status_code >= 400:
        message = response.text
        try:
            payload = response.json()
            error_message = str(payload.get("error", {}).get("message") or "").strip()
            if error_message:
                message = error_message
        except json.JSONDecodeError:
            pass
        http_error = httpx.HTTPStatusError(message, request=response.request, response=response)
        raise http_error
    payload = response.json()
    content = (
        payload.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
    )
    if isinstance(content, list):
        text = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    else:
        text = str(content or "")
    return text.strip(), {
        "provider": candidate.provider,
        "model": candidate.key,
        "model_name": candidate.model_name,
    }


def _invoke_candidate(
    candidate: ModelCandidate,
    prompt: str,
    *,
    system_instruction: str | None = None,
    **kwargs,
) -> tuple[str, dict[str, str | int | None]]:
    if candidate.provider == "gemini":
        return _call_gemini(candidate, prompt, system_instruction=system_instruction, **kwargs)
    if candidate.provider == "groq":
        return _call_groq(candidate, prompt, system_instruction=system_instruction, **kwargs)
    raise LLMConfigurationError(f"Unsupported LLM provider '{candidate.provider}'.")


def _temporary_retry_after_seconds(exc: Exception) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        retry_after = _parse_retry_after_seconds(str(exc), exc.response.headers.get("retry-after"))
        if retry_after:
            return retry_after
        if exc.response.status_code == 429:
            return 60
        if exc.response.status_code in {502, 503, 504}:
            return 30
    retry_after = _parse_retry_after_seconds(str(exc))
    if retry_after:
        return retry_after
    if _looks_like_temporary_provider_error(str(exc)):
        return 30
    return None


def generate_text_with_metadata(
    prompt: str,
    system_instruction: str | None = None,
    model: str | list[str] | tuple[str, ...] | None = None,
    **kwargs,
) -> tuple[str, dict[str, str | int | None]]:
    """Generate text using the configured provider chain and return response text plus model metadata."""
    models = _normalize_models(model)
    now = datetime.now(UTC)
    _refresh_global_cooldown(now)
    available_models = [item for item in models if _model_available(item, now)]
    if not available_models:
        nearest_retry = min(MODEL_COOLDOWNS[item.key] for item in models if item.key in MODEL_COOLDOWNS)
        retry_after_seconds = max(1, math.ceil((nearest_retry - now).total_seconds()))
        _raise_cooldown("cooldown", retry_after_seconds=retry_after_seconds)

    latest_retry_seconds: int | None = None
    configuration_errors: list[str] = []
    for candidate in available_models:
        try:
            _ensure_provider_configured(candidate.provider)
            _wait_for_rate_limit(candidate.provider)
            return _invoke_candidate(candidate, prompt, system_instruction=system_instruction, **kwargs)
        except LLMConfigurationError as exc:
            configuration_errors.append(str(exc))
            continue
        except Exception as exc:
            retry_after_seconds = _temporary_retry_after_seconds(exc)
            if retry_after_seconds:
                LOGGER.warning("%s API entered cooldown for %s: %s", _provider_label(candidate.provider), candidate.key, exc)
                _remember_model_cooldown(candidate, retry_after_seconds)
                latest_retry_seconds = retry_after_seconds or latest_retry_seconds or 30
                continue
            LOGGER.exception("%s API call failed on %s", _provider_label(candidate.provider), candidate.key)
            raise LLMError("AI generation failed unexpectedly. Please try again after a short pause.") from exc

    if configuration_errors and len(configuration_errors) == len(available_models):
        raise LLMConfigurationError(configuration_errors[0])
    _raise_cooldown("cooldown", retry_after_seconds=latest_retry_seconds or 30)


def generate_text(
    prompt: str,
    system_instruction: str | None = None,
    model: str | list[str] | tuple[str, ...] | None = None,
    **kwargs,
) -> str:
    text, _ = generate_text_with_metadata(prompt, system_instruction=system_instruction, model=model, **kwargs)
    return text
