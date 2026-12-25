"""Tests for UI session state safety, HTML diff escaping, PR creation, and model settings."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from github import GithubException, UnknownObjectException

from src.ai_client import get_default_model, get_supported_models
from src.utils import (
    create_github_pr,
    generate_html_diff,
    make_unique_branch_name,
    send_webhook_notification,
    sync_review_state,
)


def test_sync_review_state_clears_fix_when_service_yaml_or_schema_changes() -> None:
    state: dict = {}

    # Initial load establishes context.
    assert sync_review_state(state, "payment-service", "replicaCount: 1", "{}") is True
    state["ai_response"] = {"reasoning": "Fixed payment-service"}
    state["fixed_yaml"] = "replicaCount: 2"

    # Re-render with identical inputs keeps the AI fix intact.
    assert sync_review_state(state, "payment-service", "replicaCount: 1", "{}") is False
    assert state["fixed_yaml"] == "replicaCount: 2"

    # Switching to another service MUST clear the previous service's fix (wrong-service bug).
    assert sync_review_state(state, "cart-service", "replicaCount: 1", "{}") is True
    assert state["ai_response"] is None
    assert state["fixed_yaml"] is None

    # Populate fix for cart-service, then edit YAML -> must clear.
    state["ai_response"] = {"reasoning": "Fixed cart-service"}
    state["fixed_yaml"] = "replicaCount: 3"
    assert sync_review_state(state, "cart-service", "replicaCount: 2", "{}") is True
    assert state["ai_response"] is None
    assert state["fixed_yaml"] is None

    # Populate fix again, then edit schema -> must clear.
    state["ai_response"] = {"reasoning": "Fixed cart-service again"}
    state["fixed_yaml"] = "replicaCount: 4"
    assert sync_review_state(state, "cart-service", "replicaCount: 2", '{"type":"object"}') is True
    assert state["ai_response"] is None
    assert state["fixed_yaml"] is None


def test_generate_html_diff_escapes_html() -> None:
    old_yaml = "note: safe\n"
    new_yaml = "note: <script>alert('xss')</script> & <b>bold</b>\n"

    diff_html = generate_html_diff(old_yaml, new_yaml)

    assert "<script>" not in diff_html
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in diff_html
    assert "&amp;" in diff_html


def test_unique_branch_names_never_hardcoded() -> None:
    b1 = make_unique_branch_name("payment-service")
    b2 = make_unique_branch_name("payment-service")

    assert b1 != b2
    assert b1.startswith("fix/payment-service-")
    assert "compliance-v6" not in b1


def test_create_github_pr_missing_credentials() -> None:
    result = create_github_pr(
        service_name="payment-service",
        file_path="microservices/payment-service/values.yaml",
        yaml_content="replicaCount: 2\n",
        reasoning="Fix compliance",
        github_token="",
        repo_name="",
    )
    assert result.success is False
    assert result.pr_url is None
    assert result.error is not None


def test_create_github_pr_updates_existing_file_and_returns_structured_success() -> None:
    repo = MagicMock()
    repo.default_branch = "main"
    repo.get_branch.return_value = SimpleNamespace(commit=SimpleNamespace(sha="abc123"))
    repo.get_contents.return_value = SimpleNamespace(sha="file-sha-1")
    repo.create_pull.return_value = SimpleNamespace(
        html_url="https://github.com/acme/repo/pull/42"
    )
    gh_client = MagicMock()
    gh_client.get_repo.return_value = repo

    result = create_github_pr(
        service_name="payment-service",
        file_path="microservices/payment-service/values.yaml",
        yaml_content="replicaCount: 2\n",
        reasoning="Added limits",
        github_token="fake-token",
        repo_name="acme/repo",
        github_client=gh_client,
    )

    assert result.success is True
    assert result.pr_url == "https://github.com/acme/repo/pull/42"
    assert result.branch_name is not None and result.branch_name.startswith("fix/payment-service-")
    repo.update_file.assert_called_once()
    repo.create_file.assert_not_called()


def test_create_github_pr_creates_file_only_on_404() -> None:
    repo = MagicMock()
    repo.default_branch = "main"
    repo.get_branch.return_value = SimpleNamespace(commit=SimpleNamespace(sha="abc123"))
    repo.get_contents.side_effect = UnknownObjectException(404, {"message": "Not Found"}, {})
    repo.create_pull.return_value = SimpleNamespace(
        html_url="https://github.com/acme/repo/pull/43"
    )
    gh_client = MagicMock()
    gh_client.get_repo.return_value = repo

    result = create_github_pr(
        service_name="new-service",
        file_path="microservices/new-service/values.yaml",
        yaml_content="replicaCount: 2\n",
        reasoning="New file",
        github_token="fake-token",
        repo_name="acme/repo",
        github_client=gh_client,
    )

    assert result.success is True
    repo.create_file.assert_called_once()
    repo.update_file.assert_not_called()


def test_create_github_pr_failure_with_http_url_in_error_is_still_failure() -> None:
    repo = MagicMock()
    repo.default_branch = "main"
    repo.get_branch.side_effect = GithubException(
        403,
        {"message": "See https://docs.github.com/rest for details"},
        {},
    )
    gh_client = MagicMock()
    gh_client.get_repo.return_value = repo

    result = create_github_pr(
        service_name="payment-service",
        file_path="microservices/payment-service/values.yaml",
        yaml_content="replicaCount: 2\n",
        reasoning="Fix",
        github_token="fake-token",
        repo_name="acme/repo",
        github_client=gh_client,
    )

    assert result.success is False
    assert result.pr_url is None
    assert "403" in (result.error or "")


def test_send_webhook_notification(monkeypatch: pytest.MonkeyPatch) -> None:
    sent, msg = send_webhook_notification("svc", "https://example.com/pr/1", "ok", webhook_url="")
    assert sent is False
    assert "not configured" in msg.lower()

    fake_resp = MagicMock()
    fake_resp.raise_for_status.return_value = None
    monkeypatch.setattr(requests, "post", MagicMock(return_value=fake_resp))
    sent, _ = send_webhook_notification(
        "svc", "https://example.com/pr/1", "ok", webhook_url="https://hooks.example.com/test"
    )
    assert sent is True


def test_supported_models_exclude_retired_and_respect_env_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    models = get_supported_models()
    assert get_default_model() == "gemini-3.5-flash-lite"
    assert "gemini-1.5-flash" not in models
    assert "gemini-2.0-flash-exp" not in models
    assert "gemini-2.5-flash" not in models

    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    assert get_default_model() == "gemini-3.8-flash"
    assert get_supported_models()[0] == "gemini-3.8-flash"


def test_app_discovers_all_example_services_and_loads_schema() -> None:
    from src.app import find_microservices, load_default_schema

    services = find_microservices()
    assert len(services) == 12
    assert "billing-service" in services
    assert "payment-service" in services

    schema_text, err = load_default_schema()
    assert err is None
    assert "securityContext" in schema_text

