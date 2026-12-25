"""API tests using a fake AI client so tests run without a Gemini API key."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.ai_client import AIFixResponse, GeminiAIClient
from src.api import app, get_ai_client
from src.compliance import parse_schema, parse_yaml, validate_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_TEXT = (PROJECT_ROOT / "data" / "schema.json").read_text(encoding="utf-8")
COMPLIANT_YAML = (PROJECT_ROOT / "microservices" / "billing-service" / "values.yaml").read_text(
    encoding="utf-8"
)
USER_SERVICE_YAML = (PROJECT_ROOT / "microservices" / "user-service" / "values.yaml").read_text(
    encoding="utf-8"
)


class FakeAIClient:
    """Deterministic fake AI client that records prompts and returns queued responses."""

    def __init__(self, responses: list[AIFixResponse], configured: bool = True) -> None:
        self._responses = list(responses)
        self._configured = configured
        self.calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return self._configured

    def generate_fix(self, prompt: str, model_name: str) -> AIFixResponse:
        self.calls.append((prompt, model_name))
        if not self._responses:
            raise AssertionError("FakeAIClient ran out of queued responses.")
        return self._responses.pop(0)


@pytest.fixture(autouse=True)
def clear_overrides_and_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def test_healthz_and_readyz_without_gemini_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    client = TestClient(app)

    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "ai_configured": False,
        "default_model": "gemini-3.8-flash",
    }


def test_already_compliant_skips_ai_call() -> None:
    fake_ai = FakeAIClient(responses=[])
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={"yaml_content": COMPLIANT_YAML, "schema_content": SCHEMA_TEXT},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "already_compliant"
    assert body["compliant"] is True
    assert body["ai_called"] is False
    assert body["patch"] == {}
    assert len(fake_ai.calls) == 0


def test_missing_gemini_key_returns_clear_503_only_when_ai_needed() -> None:
    # Real client with no GEMINI_API_KEY in environment.
    app.dependency_overrides[get_ai_client] = lambda: GeminiAIClient(api_key="")
    client = TestClient(app)

    # Compliant file still succeeds without a key.
    ok_resp = client.post(
        "/api/analyze",
        json={"yaml_content": COMPLIANT_YAML, "schema_content": SCHEMA_TEXT},
    )
    assert ok_resp.status_code == 200

    # Non-compliant file fails clearly with 503.
    err_resp = client.post(
        "/api/analyze",
        json={"yaml_content": USER_SERVICE_YAML, "schema_content": SCHEMA_TEXT},
    )
    assert err_resp.status_code == 503
    assert "GEMINI_API_KEY" in err_resp.json()["detail"]


def test_analyze_valid_patch_masks_secrets_and_restores_them() -> None:
    fake_ai = FakeAIClient(
        responses=[
            AIFixResponse(
                patch={
                    "resources": {
                        "limits": {"cpu": "400m", "memory": "512Mi"},
                    },
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 1000,
                    },
                    # AI attempts to alter an existing valid field; safe_merge must block it.
                    "replicaCount": 99,
                },
                reasoning="Added missing resource limits and non-root security context.",
            )
        ]
    )
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={
            "yaml_content": USER_SERVICE_YAML,
            "schema_content": SCHEMA_TEXT,
            "model_name": "gemini-3.5-flash-lite",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "fixed"
    assert body["compliant"] is True
    assert body["ai_called"] is True
    assert body["retries"] == 0
    assert body["secrets_masked"] == 1
    assert body["errors_after"] == []

    # Secret was masked before reaching the AI.
    assert len(fake_ai.calls) == 1
    sent_prompt, sent_model = fake_ai.calls[0]
    assert sent_model == "gemini-3.5-flash-lite"
    assert "fake-example-password-do-not-leak" not in sent_prompt
    assert "__REDACTED_SECRET_1__" in sent_prompt

    # Secret is restored in final YAML, existing replicaCount is preserved, and schema passes.
    fixed_dict = parse_yaml(body["fixed_yaml"])
    assert fixed_dict["database"]["password"] == "fake-example-password-do-not-leak"
    assert fixed_dict["replicaCount"] == 2
    assert validate_values(fixed_dict, parse_schema(SCHEMA_TEXT)) == []


def test_analyze_retries_once_when_first_patch_still_invalid() -> None:
    fake_ai = FakeAIClient(
        responses=[
            # 1st try: forgets securityContext.
            AIFixResponse(
                patch={"resources": {"limits": {"cpu": "400m", "memory": "512Mi"}}},
                reasoning="Added limits only.",
            ),
            # 2nd try (retry): includes both limits and securityContext.
            AIFixResponse(
                patch={
                    "resources": {"limits": {"cpu": "400m", "memory": "512Mi"}},
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                },
                reasoning="Added limits and non-root security context.",
            ),
        ]
    )
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={"yaml_content": USER_SERVICE_YAML, "schema_content": SCHEMA_TEXT},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["retries"] == 1
    assert len(fake_ai.calls) == 2
    # Retry prompt includes the previous validation failure.
    retry_prompt = fake_ai.calls[1][0]
    assert "PREVIOUS ATTEMPT FAILED SCHEMA VALIDATION" in retry_prompt
    assert "securityContext" in retry_prompt


def test_analyze_returns_422_when_patch_still_invalid_after_retry() -> None:
    bad_response = AIFixResponse(
        patch={"resources": {"limits": {"cpu": "400m"}}},
        reasoning="Incomplete fix.",
    )
    fake_ai = FakeAIClient(responses=[bad_response, bad_response])
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={"yaml_content": USER_SERVICE_YAML, "schema_content": SCHEMA_TEXT},
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "failed schema validation" in detail["message"].lower()
    assert len(detail["errors_after"]) > 0
    assert len(fake_ai.calls) == 2


def test_analyze_returns_400_on_bad_yaml_or_schema() -> None:
    fake_ai = FakeAIClient(responses=[])
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    bad_yaml = client.post(
        "/api/analyze",
        json={"yaml_content": "a: [1, 2", "schema_content": SCHEMA_TEXT},
    )
    assert bad_yaml.status_code == 400

    bad_schema = client.post(
        "/api/analyze",
        json={"yaml_content": COMPLIANT_YAML, "schema_content": "{bad json"},
    )
    assert bad_schema.status_code == 400
