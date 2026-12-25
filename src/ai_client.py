"""AI client abstraction for generating Helm compliance patches."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

DEFAULT_MODEL = "gemini-3.5-flash-lite"
FAKE_AI_MODEL_NAME = "fake-ai"
SUPPORTED_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
)


class AIFixResponse(BaseModel):
    """Structured response expected from the AI model."""

    patch: dict[str, Any] = Field(
        description=(
            "A dictionary containing ONLY the missing fields or fixes for fields "
            "that failed schema validation. Do not modify valid existing fields."
        )
    )
    reasoning: str = Field(description="Short explanation of the compliance fixes made.")


@dataclass(frozen=True)
class AIGenerationResult:
    """Validated AI fix paired with optional provider token usage metadata."""

    fix: AIFixResponse
    token_count: int | None = None


class AIConfigurationError(RuntimeError):
    """Raised when the AI provider is not configured (e.g. missing API key)."""


class AIResponseError(RuntimeError):
    """Raised when the AI provider returns an invalid or unusable response."""


def get_default_model() -> str:
    """Read the default Gemini model name from GEMINI_MODEL, falling back to a supported model."""
    return os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def get_supported_models() -> list[str]:
    """Return supported model names, putting the configured default first."""
    default = get_default_model()
    models = [default]
    for model in SUPPORTED_MODELS:
        if model not in models:
            models.append(model)
    return models


class AIClient(Protocol):
    """Minimal interface so tests can swap in a fake AI client without a Gemini key."""

    is_fake: bool

    def is_configured(self) -> bool: ...

    def generate_fix(self, prompt: str, model_name: str) -> AIGenerationResult: ...


def _extract_token_count(response: Any) -> int | None:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return None
    total = getattr(usage, "total_token_count", None)
    if isinstance(total, int) and total >= 0:
        return total
    return None


def _is_transient_provider_error(exc: Exception) -> bool:
    text = str(exc).upper()
    return any(code in text for code in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED"))


class GeminiAIClient:
    """Lazy Gemini client that allows the app to start without GEMINI_API_KEY."""

    is_fake: bool = False

    def __init__(
        self,
        api_key: str | None = None,
        max_transient_retries: int = 2,
        retry_backoff_seconds: float = 1.5,
    ) -> None:
        self._explicit_api_key = api_key
        self._max_transient_retries = max(0, max_transient_retries)
        self._retry_backoff_seconds = max(0.0, retry_backoff_seconds)

    def _resolve_api_key(self) -> str:
        if self._explicit_api_key is not None:
            return self._explicit_api_key.strip()
        return os.getenv("GEMINI_API_KEY", "").strip()

    def is_configured(self) -> bool:
        return bool(self._resolve_api_key())

    def generate_fix(self, prompt: str, model_name: str) -> AIGenerationResult:
        api_key = self._resolve_api_key()
        if not api_key:
            raise AIConfigurationError(
                "GEMINI_API_KEY is not set. Configure GEMINI_API_KEY in your environment to run AI fixes."
            )

        client = genai.Client(api_key=api_key)
        last_exc: Exception | None = None
        for attempt in range(self._max_transient_retries + 1):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                    ),
                )
                if not response.text:
                    raise AIResponseError("AI model returned an empty response.")
                parsed = AIFixResponse.model_validate_json(response.text)
                return AIGenerationResult(fix=parsed, token_count=_extract_token_count(response))
            except AIConfigurationError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < self._max_transient_retries and _is_transient_provider_error(exc):
                    time.sleep(self._retry_backoff_seconds * (attempt + 1))
                    continue
                raise AIResponseError(f"AI generation failed: {exc}") from exc

        raise AIResponseError(f"AI generation failed: {last_exc}")


class DeterministicFakeAIClient:
    """Deterministic local AI client used only when USE_FAKE_AI=true (e.g., CI kind smoke tests)."""

    is_fake: bool = True

    def is_configured(self) -> bool:
        return True

    def generate_fix(self, prompt: str, model_name: str) -> AIGenerationResult:
        patch = {
            "replicaCount": 2,
            "image": {"repository": "ghcr.io/example/service", "tag": "1.0.0"},
            "resources": {
                "requests": {"cpu": "100m", "memory": "128Mi"},
                "limits": {"cpu": "250m", "memory": "256Mi"},
            },
            "livenessProbe": {
                "httpGet": {"path": "/healthz", "port": 8080},
                "initialDelaySeconds": 10,
                "periodSeconds": 15,
            },
            "readinessProbe": {
                "httpGet": {"path": "/readyz", "port": 8080},
                "initialDelaySeconds": 5,
                "periodSeconds": 10,
            },
            "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
        }
        return AIGenerationResult(
            fix=AIFixResponse(
                patch=patch,
                reasoning=f"Deterministic fake AI compliance defaults ({model_name}).",
            ),
            token_count=150,
        )
