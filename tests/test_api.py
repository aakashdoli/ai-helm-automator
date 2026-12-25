"""API tests using a fake AI client and temporary SQLite DB (no Gemini key required)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.ai_client import AIFixResponse, AIGenerationResult, GeminiAIClient
from src.api import app, get_ai_client, get_event_store
from src.compliance import parse_schema, parse_yaml, validate_values
from src.events import EventStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_TEXT = (PROJECT_ROOT / "data" / "schema.json").read_text(encoding="utf-8")
COMPLIANT_YAML = (PROJECT_ROOT / "microservices" / "billing-service" / "values.yaml").read_text(
    encoding="utf-8"
)
USER_SERVICE_YAML = (PROJECT_ROOT / "microservices" / "user-service" / "values.yaml").read_text(
    encoding="utf-8"
)


class FakeAIClient:
    """Deterministic mock AI client for testing real-model API flows without a Gemini key."""

    is_fake: bool = False

    def __init__(
        self,
        responses: list[AIFixResponse | AIGenerationResult],
        configured: bool = True,
        default_token_count: int | None = 350,
    ) -> None:
        self._responses = list(responses)
        self._configured = configured
        self._default_token_count = default_token_count
        self.calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return self._configured

    def generate_fix(self, prompt: str, model_name: str) -> AIGenerationResult:
        self.calls.append((prompt, model_name))
        if not self._responses:
            raise AssertionError("FakeAIClient ran out of queued responses.")
        item = self._responses.pop(0)
        if isinstance(item, AIGenerationResult):
            return item
        return AIGenerationResult(fix=item, token_count=self._default_token_count)


@pytest.fixture(autouse=True)
def isolated_env_and_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("MANUAL_FIX_TIME_SECONDS", raising=False)
    store = EventStore(tmp_path / "test_events.db")
    app.dependency_overrides.clear()
    app.dependency_overrides[get_event_store] = lambda: store
    yield store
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
        "db_ready": True,
    }


def test_already_compliant_skips_ai_call_and_does_not_record_fix(isolated_env_and_db: EventStore) -> None:
    fake_ai = FakeAIClient(responses=[])
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={
            "yaml_content": COMPLIANT_YAML,
            "schema_content": SCHEMA_TEXT,
            "service_name": "billing-service",
            "team_name": "payments",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "already_compliant"
    assert body["compliant"] is True
    assert body["ai_called"] is False
    assert body["fix_id"] is None
    assert body["patch"] == {}
    assert len(fake_ai.calls) == 0
    assert isolated_env_and_db.list_events(source="real") == []


def test_missing_gemini_key_returns_clear_503_only_when_ai_needed() -> None:
    app.dependency_overrides[get_ai_client] = lambda: GeminiAIClient(api_key="")
    client = TestClient(app)

    ok_resp = client.post(
        "/api/analyze",
        json={"yaml_content": COMPLIANT_YAML, "schema_content": SCHEMA_TEXT},
    )
    assert ok_resp.status_code == 200

    err_resp = client.post(
        "/api/analyze",
        json={"yaml_content": USER_SERVICE_YAML, "schema_content": SCHEMA_TEXT},
    )
    assert err_resp.status_code == 503
    assert "GEMINI_API_KEY" in err_resp.json()["detail"]


def test_analyze_valid_patch_masks_secrets_restores_them_and_logs_event(
    isolated_env_and_db: EventStore,
) -> None:
    fake_ai = FakeAIClient(
        responses=[
            AIGenerationResult(
                fix=AIFixResponse(
                    patch={
                        "resources": {"limits": {"cpu": "400m", "memory": "512Mi"}},
                        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                        "replicaCount": 99,
                    },
                    reasoning="Added missing resource limits and non-root security context.",
                ),
                token_count=412,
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
            "service_name": "user-service",
            "team_name": "identity",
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
    assert body["token_count"] == 412
    assert body["fix_id"] is not None

    # Secret was masked before reaching the AI.
    assert len(fake_ai.calls) == 1
    sent_prompt, sent_model = fake_ai.calls[0]
    assert sent_model == "gemini-3.5-flash-lite"
    assert "fake-example-password-do-not-leak" not in sent_prompt
    assert "__REDACTED_SECRET_1__" in sent_prompt

    # Secret restored in returned YAML, existing replicaCount preserved, schema passes.
    fixed_dict = parse_yaml(body["fixed_yaml"])
    assert fixed_dict["database"]["password"] == "fake-example-password-do-not-leak"
    assert fixed_dict["replicaCount"] == 2
    assert validate_values(fixed_dict, parse_schema(SCHEMA_TEXT)) == []

    # Saved event in SQLite has deterministic jsonschema error types and NO secrets/YAML.
    saved = isolated_env_and_db.get_event(body["fix_id"])
    assert saved is not None
    assert saved["service_name"] == "user-service"
    assert saved["team_name"] == "identity"
    assert saved["model_name"] == "gemini-3.5-flash-lite"
    assert saved["error_types"] == ["resources_limits", "security_context"]
    assert saved["token_count"] == 412
    assert saved["passed_schema"] is True
    assert saved["decision"] == "pending"
    assert saved["source"] == "real"
    assert "fake-example-password-do-not-leak" not in str(saved)


def test_analyze_retries_once_and_sums_tokens(isolated_env_and_db: EventStore) -> None:
    fake_ai = FakeAIClient(
        responses=[
            AIGenerationResult(
                fix=AIFixResponse(
                    patch={"resources": {"limits": {"cpu": "400m", "memory": "512Mi"}}},
                    reasoning="Added limits only.",
                ),
                token_count=200,
            ),
            AIGenerationResult(
                fix=AIFixResponse(
                    patch={
                        "resources": {"limits": {"cpu": "400m", "memory": "512Mi"}},
                        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
                    },
                    reasoning="Added limits and non-root security context.",
                ),
                token_count=250,
            ),
        ]
    )
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={
            "yaml_content": USER_SERVICE_YAML,
            "schema_content": SCHEMA_TEXT,
            "service_name": "user-service",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["retries"] == 1
    assert body["token_count"] == 450
    assert len(fake_ai.calls) == 2
    retry_prompt = fake_ai.calls[1][0]
    assert "PREVIOUS ATTEMPT FAILED SCHEMA VALIDATION" in retry_prompt
    assert "securityContext" in retry_prompt

    saved = isolated_env_and_db.get_event(body["fix_id"])
    assert saved is not None
    assert saved["token_count"] == 450
    assert saved["passed_schema"] is True


def test_analyze_returns_422_and_logs_failed_schema_event(
    isolated_env_and_db: EventStore,
) -> None:
    bad_response = AIFixResponse(
        patch={"resources": {"limits": {"cpu": "400m"}}},
        reasoning="Incomplete fix.",
    )
    fake_ai = FakeAIClient(responses=[bad_response, bad_response], default_token_count=120)
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    response = client.post(
        "/api/analyze",
        json={
            "yaml_content": USER_SERVICE_YAML,
            "schema_content": SCHEMA_TEXT,
            "service_name": "user-service",
        },
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "failed schema validation" in detail["message"].lower()
    assert len(detail["errors_after"]) > 0
    assert detail["fix_id"] is not None

    saved = isolated_env_and_db.get_event(detail["fix_id"])
    assert saved is not None
    assert saved["passed_schema"] is False
    assert saved["token_count"] == 240


def test_decision_pr_status_and_metrics_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    isolated_env_and_db: EventStore,
) -> None:
    client = TestClient(app)

    # Empty metrics work cleanly.
    empty_metrics = client.get("/api/metrics")
    assert empty_metrics.status_code == 200
    assert empty_metrics.json()["proposed"] == 0
    assert empty_metrics.json()["acceptance_rate"] is None
    assert empty_metrics.json()["estimated_time_saved_status"] == "not measured yet"

    # Seed 3 real events via the store and decide each via API endpoints.
    e_accept = isolated_env_and_db.record_fix(
        service_name="payment-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag"],
        response_time_ms=300,
        token_count=200,
        passed_schema=True,
    )
    e_edit = isolated_env_and_db.record_fix(
        service_name="order-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["security_context"],
        response_time_ms=320,
        token_count=210,
        passed_schema=True,
    )
    e_reject = isolated_env_and_db.record_fix(
        service_name="cart-service",
        team_name="checkout",
        model_name="gemini-3.8-flash",
        error_types=["liveness_probe"],
        response_time_ms=280,
        token_count=190,
        passed_schema=True,
    )

    r1 = client.post(
        f"/api/events/{e_accept['fix_id']}/decision",
        json={
            "decision": "accepted",
            "review_time_seconds": 30.0,
            "pr_url": "https://github.com/acme/repo/pull/10",
            "pr_status": "open",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["decision"] == "accepted"

    r2 = client.post(
        f"/api/events/{e_edit['fix_id']}/decision",
        json={
            "decision": "edited_then_accepted",
            "review_time_seconds": 60.0,
            "pr_url": "https://github.com/acme/repo/pull/11",
            "pr_status": "open",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["decision"] == "edited_then_accepted"

    # Rejected without reason fails with 400.
    bad_reject = client.post(
        f"/api/events/{e_reject['fix_id']}/decision",
        json={"decision": "rejected", "review_time_seconds": 25.0},
    )
    assert bad_reject.status_code == 400

    r3 = client.post(
        f"/api/events/{e_reject['fix_id']}/decision",
        json={
            "decision": "rejected",
            "reject_reason": "not needed",
            "review_time_seconds": 25.0,
        },
    )
    assert r3.status_code == 200
    assert r3.json()["reject_reason"] == "not needed"

    # Unknown fix returns 404.
    assert (
        client.post(
            "/api/events/does-not-exist/decision",
            json={"decision": "accepted", "review_time_seconds": 10.0},
        ).status_code
        == 404
    )

    # Update PR status to merged.
    pr_resp = client.patch(
        f"/api/events/{e_accept['fix_id']}/pr",
        json={"pr_status": "merged"},
    )
    assert pr_resp.status_code == 200
    assert pr_resp.json()["pr_status"] == "merged"

    # Metrics with MANUAL_FIX_TIME_SECONDS configured.
    monkeypatch.setenv("MANUAL_FIX_TIME_SECONDS", "240")
    metrics_resp = client.get("/api/metrics", params={"source": "real"})
    assert metrics_resp.status_code == 200
    m = metrics_resp.json()
    assert m["decided"] == 3
    assert m["accepted_total"] == 2
    assert m["acceptance_rate_pct"] == 66.7
    assert m["median_review_time_seconds"] == 30.0
    assert m["estimated_time_saved_status"] == "measured"
    assert m["estimated_time_saved_per_fix_seconds"] == 210.0
    assert m["estimated_total_time_saved_seconds"] == 420.0

    # Team filter works.
    team_events = client.get("/api/events", params={"source": "real", "team_name": "payments"})
    assert team_events.status_code == 200
    assert len(team_events.json()) == 2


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


def test_gemini_client_retries_once_on_transient_503(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from src import ai_client as ai_mod

    attempts = {"count": 0}

    class FakeModels:
        def generate_content(self, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("503 UNAVAILABLE: high demand")
            return SimpleNamespace(
                text='{"patch": {"replicaCount": 2}, "reasoning": "ok"}',
                usage_metadata=SimpleNamespace(total_token_count=111),
            )

    monkeypatch.setattr(
        ai_mod.genai,
        "Client",
        lambda api_key: SimpleNamespace(models=FakeModels()),
    )

    client = GeminiAIClient(
        api_key="fake-test-key",
        max_transient_retries=2,
        retry_backoff_seconds=0.0,
    )
    result = client.generate_fix("prompt", "gemini-3.5-flash-lite")

    assert attempts["count"] == 2
    assert result.fix.patch == {"replicaCount": 2}
    assert result.token_count == 111


def test_fake_ai_always_records_source_test_and_model_fake_ai(
    monkeypatch: pytest.MonkeyPatch,
    isolated_env_and_db: EventStore,
) -> None:
    monkeypatch.setenv("USE_FAKE_AI", "true")
    client = TestClient(app)

    # Even if the caller passes source='real' and a Gemini model name, fake AI overrides both.
    response = client.post(
        "/api/analyze",
        json={
            "yaml_content": "replicaCount: 1\n",
            "schema_content": SCHEMA_TEXT,
            "model_name": "gemini-3.8-flash",
            "service_name": "smoke-service",
            "team_name": "platform",
            "source": "real",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "test"
    assert body["model_name"] == "fake-ai"

    saved = isolated_env_and_db.get_event(body["fix_id"])
    assert saved is not None
    assert saved["source"] == "test"
    assert saved["model_name"] == "fake-ai"

    # Real endpoints must NEVER include fake-ai test events.
    assert client.get("/api/events", params={"source": "real"}).json() == []
    assert client.get("/api/metrics", params={"source": "real"}).json()["proposed"] == 0
    assert len(client.get("/api/events", params={"source": "test"}).json()) == 1


def test_validate_endpoint_checks_yaml_schema_and_placeholder_without_calling_ai() -> None:
    fake_ai = FakeAIClient(responses=[])
    app.dependency_overrides[get_ai_client] = lambda: fake_ai
    client = TestClient(app)

    # 1. Valid compliant YAML without placeholder passes.
    ok_resp = client.post(
        "/api/validate",
        json={"yaml_content": COMPLIANT_YAML, "schema_content": SCHEMA_TEXT},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"valid": True, "has_placeholder": False, "errors": []}

    # 2. YAML containing REPLACE_WITH_RELEASE_TAG is rejected even though it matches JSON Schema.
    placeholder_yaml = COMPLIANT_YAML.replace('"3.4.1"', '"REPLACE_WITH_RELEASE_TAG"')
    ph_resp = client.post(
        "/api/validate",
        json={"yaml_content": placeholder_yaml, "schema_content": SCHEMA_TEXT},
    )
    assert ph_resp.status_code == 200
    ph_body = ph_resp.json()
    assert ph_body["valid"] is False
    assert ph_body["has_placeholder"] is True
    assert any(err["error_type"] == "placeholder_value" for err in ph_body["errors"])

    # 3. Broken YAML syntax returns valid=False.
    bad_yaml_resp = client.post(
        "/api/validate",
        json={"yaml_content": "replicaCount: [broken", "schema_content": SCHEMA_TEXT},
    )
    assert bad_yaml_resp.status_code == 200
    assert bad_yaml_resp.json()["valid"] is False
    assert bad_yaml_resp.json()["errors"][0]["error_type"] == "yaml_syntax"

    # 4. Schema-failing YAML returns valid=False.
    schema_fail_resp = client.post(
        "/api/validate",
        json={"yaml_content": "replicaCount: 0\n", "schema_content": SCHEMA_TEXT},
    )
    assert schema_fail_resp.status_code == 200
    assert schema_fail_resp.json()["valid"] is False

    # AI was never called.
    assert len(fake_ai.calls) == 0


def test_second_decision_returns_409_and_release_allows_retry(
    isolated_env_and_db: EventStore,
) -> None:
    client = TestClient(app)
    event = isolated_env_and_db.record_fix(
        service_name="payment-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag"],
        response_time_ms=300,
        token_count=200,
        passed_schema=True,
    )
    fix_id = event["fix_id"]

    # First decision succeeds.
    first = client.post(
        f"/api/events/{fix_id}/decision",
        json={"decision": "accepted", "review_time_seconds": 20.0},
    )
    assert first.status_code == 200
    assert first.json()["decision"] == "accepted"

    # Second decision returns 409 Conflict and preserves the first decision.
    second = client.post(
        f"/api/events/{fix_id}/decision",
        json={"decision": "rejected", "reject_reason": "unsafe", "review_time_seconds": 25.0},
    )
    assert second.status_code == 409
    stored = isolated_env_and_db.get_event(fix_id)
    assert stored is not None and stored["decision"] == "accepted"

    # Release succeeds while no PR URL is attached, letting the user retry.
    rel = client.post(f"/api/events/{fix_id}/decision/release")
    assert rel.status_code == 200
    assert rel.json()["decision"] == "pending"

    retry = client.post(
        f"/api/events/{fix_id}/decision",
        json={"decision": "edited_then_accepted", "review_time_seconds": 40.0},
    )
    assert retry.status_code == 200
    assert retry.json()["decision"] == "edited_then_accepted"

    # Once a PR URL is attached, release returns 409.
    attach = client.patch(
        f"/api/events/{fix_id}/pr",
        json={"pr_url": "https://github.com/acme/repo/pull/55", "pr_status": "open"},
    )
    assert attach.status_code == 200
    rel_after_pr = client.post(f"/api/events/{fix_id}/decision/release")
    assert rel_after_pr.status_code == 409

