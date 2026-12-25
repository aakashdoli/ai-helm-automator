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
    state["fix_shown_at"] = 123.45
    state["edit_mode"] = True
    state["reject_mode"] = True
    state["decision_saved"] = {"decision": "accepted"}
    assert sync_review_state(state, "cart-service", "replicaCount: 1", "{}") is True
    assert state["ai_response"] is None
    assert state["fixed_yaml"] is None
    assert state["fix_shown_at"] is None
    assert state["edit_mode"] is False
    assert state["reject_mode"] is False
    assert state["decision_saved"] is None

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


def test_compute_review_time_seconds_and_submit_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app import compute_review_time_seconds, submit_decision

    assert compute_review_time_seconds(None, now=100.0) is None
    assert compute_review_time_seconds(100.0, now=142.346) == 42.35
    assert compute_review_time_seconds(150.0, now=140.0) == 0.0

    fake_resp = MagicMock()
    fake_resp.ok = True
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"fix_id": "abc", "decision": "accepted"}
    mock_post = MagicMock(return_value=fake_resp)
    monkeypatch.setattr(requests, "post", mock_post)

    saved, err, status_code = submit_decision(
        "abc",
        decision="accepted",
        review_time_seconds=42.35,
        pr_url="https://github.com/acme/repo/pull/5",
        pr_status="open",
    )
    assert err is None
    assert status_code == 200
    assert saved == {"fix_id": "abc", "decision": "accepted"}
    mock_post.assert_called_once()


def test_placeholder_detection_and_unchanged_edit_classification() -> None:
    from src.app import determine_acceptance_decision
    from src.compliance import contains_placeholder

    assert contains_placeholder("image:\n  tag: REPLACE_WITH_RELEASE_TAG\n") is True
    assert contains_placeholder("image:\n  tag: 1.2.3\n") is False

    assert determine_acceptance_decision("replicaCount: 2\n", "replicaCount: 2\n") == "accepted"
    assert determine_acceptance_decision("replicaCount: 2\n", "  replicaCount: 2  ") == "accepted"
    assert (
        determine_acceptance_decision("replicaCount: 2\n", "replicaCount: 3\n")
        == "edited_then_accepted"
    )


def test_execute_accept_flow_blocks_invalid_or_placeholder_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app import execute_accept_flow

    val_resp = MagicMock()
    val_resp.ok = True
    val_resp.json.return_value = {
        "valid": False,
        "has_placeholder": True,
        "errors": [{"path": "image.tag", "message": "Contains placeholder REPLACE_WITH_RELEASE_TAG"}],
    }
    mock_post = MagicMock(return_value=val_resp)
    monkeypatch.setattr(requests, "post", mock_post)
    pr_creator = MagicMock()

    ok, msg, saved, pr_result = execute_accept_flow(
        fix_id="fix-1",
        service_name="payment-service",
        proposed_yaml="image:\n  tag: REPLACE_WITH_RELEASE_TAG\n",
        yaml_to_commit="image:\n  tag: REPLACE_WITH_RELEASE_TAG\n",
        schema_content="{}",
        reasoning="Fix",
        review_time_seconds=12.0,
        github_configured=True,
        pr_creator=pr_creator,
    )

    assert ok is False
    assert "REPLACE_WITH_RELEASE_TAG" in msg
    assert saved is None
    assert pr_result is None
    # Only /api/validate was called — decision was NEVER claimed and PR was NEVER created.
    assert mock_post.call_count == 1
    assert mock_post.call_args[0][0].endswith("/api/validate")
    pr_creator.assert_not_called()


def test_execute_accept_flow_claims_before_pr_and_releases_on_pr_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app import execute_accept_flow
    from src.utils import PRResult

    call_log: list[str] = []

    def fake_post(url, **kwargs):
        resp = MagicMock()
        if url.endswith("/api/validate"):
            call_log.append("validate")
            resp.ok = True
            resp.status_code = 200
            resp.json.return_value = {"valid": True, "has_placeholder": False, "errors": []}
        elif url.endswith("/decision"):
            call_log.append(f"claim:{kwargs['json']['decision']}")
            resp.ok = True
            resp.status_code = 200
            resp.json.return_value = {"fix_id": "fix-2", "decision": kwargs["json"]["decision"]}
        elif url.endswith("/decision/release"):
            call_log.append("release")
            resp.ok = True
            resp.status_code = 200
            resp.json.return_value = {"fix_id": "fix-2", "decision": "pending"}
        return resp

    def failing_pr_creator(**kwargs):
        call_log.append("open_pr")
        return PRResult(success=False, error="GitHub 500 error")

    monkeypatch.setattr(requests, "post", fake_post)

    ok, msg, saved, _ = execute_accept_flow(
        fix_id="fix-2",
        service_name="order-service",
        proposed_yaml="replicaCount: 2\n",
        yaml_to_commit="replicaCount: 2\n",  # unchanged -> saved as 'accepted'
        schema_content="{}",
        reasoning="Fix",
        review_time_seconds=15.0,
        github_configured=True,
        pr_creator=failing_pr_creator,
    )

    assert ok is False
    assert "GitHub 500 error" in msg
    assert saved is None
    # Exact order: validate -> claim('accepted') BEFORE open_pr -> release on failure.
    assert call_log == ["validate", "claim:accepted", "open_pr", "release"]


def test_fetch_github_pr_status_open_merged_closed() -> None:
    from src.utils import fetch_github_pr_status, parse_github_pr_url

    assert parse_github_pr_url("https://github.com/acme/repo/pull/42") == ("acme/repo", 42)
    assert parse_github_pr_url("not-a-pr-url") is None

    for merged, state, expected in [
        (True, "closed", "merged"),
        (False, "closed", "closed"),
        (False, "open", "open"),
    ]:
        repo = MagicMock()
        repo.get_pull.return_value = SimpleNamespace(merged=merged, state=state)
        gh = MagicMock()
        gh.get_repo.return_value = repo
        status, err = fetch_github_pr_status(
            "https://github.com/acme/repo/pull/42", github_client=gh
        )
        assert err is None
        assert status == expected


def test_final_version_displays_accepted_yaml_without_placeholder_and_never_stores_in_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app import execute_accept_flow, select_display_yaml

    ai_suggested = "image:\n  repository: ghcr.io/acme/payment-service\n  tag: REPLACE_WITH_RELEASE_TAG\n"
    edited_final = "image:\n  repository: ghcr.io/acme/payment-service\n  tag: 1.2.0\n"

    # Before a decision, show the AI suggestion.
    title, yaml_shown = select_display_yaml(ai_suggested, None, None)
    assert title == "Proposed Changes (Diff)"
    assert yaml_shown == ai_suggested

    # After edited_then_accepted, show "Final version" with the edited YAML and no placeholder.
    decision_record = {"fix_id": "fix-99", "decision": "edited_then_accepted"}
    title_after, yaml_after = select_display_yaml(ai_suggested, decision_record, edited_final)
    assert title_after == "Final version"
    assert yaml_after == edited_final
    assert "1.2.0" in yaml_after
    assert "REPLACE_WITH_RELEASE_TAG" not in yaml_after

    # Switching services clears accepted_yaml from session state.
    state = {"review_context_key": ("payment-service", "a", "s"), "accepted_yaml": edited_final}
    sync_review_state(state, "billing-service", "b", "s")
    assert state["accepted_yaml"] is None

    # Decision API payload never sends YAML content to the database.
    sent_decision_payloads: list[dict] = []

    def fake_post(url, json=None, timeout=None):
        resp = MagicMock()
        resp.ok = True
        resp.status_code = 200
        if url.endswith("/api/validate"):
            resp.json.return_value = {"valid": True, "has_placeholder": False, "errors": []}
        elif url.endswith("/decision"):
            sent_decision_payloads.append(json or {})
            resp.json.return_value = {"fix_id": "fix-99", "decision": "edited_then_accepted"}
        return resp

    monkeypatch.setattr(requests, "post", fake_post)
    ok, _, saved, _ = execute_accept_flow(
        fix_id="fix-99",
        service_name="payment-service",
        proposed_yaml=ai_suggested,
        yaml_to_commit=edited_final,
        schema_content="{}",
        reasoning="Fix",
        review_time_seconds=20.0,
        github_configured=False,
    )
    assert ok is True
    assert saved is not None
    assert len(sent_decision_payloads) == 1
    assert "yaml" not in str(sent_decision_payloads[0]).lower()
    assert "1.2.0" not in str(sent_decision_payloads[0])


