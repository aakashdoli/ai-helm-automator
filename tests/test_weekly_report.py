"""Tests for weekly Slack summary formatting, dry-run mode, and failure handling."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from src.weekly_report import format_weekly_message, main, run_weekly_report


def test_format_weekly_message_zero_fixes() -> None:
    msg = format_weekly_message({"proposed": 0, "decided": 0, "accepted_total": 0, "source": "real"})
    assert msg == "No fixes this week."


def test_format_weekly_message_only_pending_fixes_is_honest() -> None:
    msg = format_weekly_message(
        {
            "proposed": 3,
            "decided": 0,
            "pending": 3,
            "accepted_total": 0,
            "acceptance_rate_pct": None,
            "error_type_stats": [
                {
                    "error_type": "image_tag",
                    "proposed": 3,
                    "decided": 0,
                    "accepted_total": 0,
                    "acceptance_rate": None,
                    "acceptance_rate_pct": None,
                }
            ],
            "source": "real",
        }
    )
    assert "3 fixes proposed" in msg
    assert "0 decided yet" in msg
    assert "0%" not in msg


def test_format_weekly_message_full_summary() -> None:
    msg = format_weekly_message(
        {
            "proposed": 12,
            "decided": 10,
            "pending": 2,
            "accepted_total": 7,
            "acceptance_rate_pct": 70.0,
            "error_type_stats": [
                {
                    "error_type": "resources_limits",
                    "proposed": 6,
                    "decided": 5,
                    "accepted_total": 4,
                    "acceptance_rate": 0.8,
                    "acceptance_rate_pct": 80.0,
                },
                {
                    "error_type": "liveness_probe",
                    "proposed": 4,
                    "decided": 4,
                    "accepted_total": 1,
                    "acceptance_rate": 0.25,
                    "acceptance_rate_pct": 25.0,
                },
            ],
            "source": "real",
        }
    )

    assert (
        msg == "This week: 12 fixes proposed, 7 of 10 decided were accepted (70.0%). "
        "Most common issue: resources_limits. "
        "Lowest acceptance: liveness_probe (25.0% of 4)."
    )


def test_format_weekly_message_singular_vs_plural_and_test_prefix() -> None:
    one_pending = format_weekly_message(
        {
            "proposed": 1,
            "decided": 0,
            "pending": 1,
            "accepted_total": 0,
            "acceptance_rate_pct": None,
            "error_type_stats": [{"error_type": "image", "proposed": 1, "decided": 0}],
            "source": "test",
        }
    )
    assert one_pending == (
        "[TEST DATA] This week: 1 fix proposed, 0 decided yet (1 pending). "
        "Most common issue: image."
    )

    one_decided = format_weekly_message(
        {
            "proposed": 1,
            "decided": 1,
            "pending": 0,
            "accepted_total": 1,
            "acceptance_rate_pct": 100.0,
            "error_type_stats": [
                {
                    "error_type": "image_tag",
                    "proposed": 1,
                    "decided": 1,
                    "accepted_total": 1,
                    "acceptance_rate": 1.0,
                    "acceptance_rate_pct": 100.0,
                }
            ],
            "source": "real",
        }
    )
    assert one_decided.startswith("This week: 1 fix proposed, 1 of 1 decided")

    two_decided = format_weekly_message(
        {
            "proposed": 2,
            "decided": 2,
            "pending": 0,
            "accepted_total": 1,
            "acceptance_rate_pct": 50.0,
            "error_type_stats": [
                {
                    "error_type": "image_tag",
                    "proposed": 2,
                    "decided": 2,
                    "accepted_total": 1,
                    "acceptance_rate": 0.5,
                    "acceptance_rate_pct": 50.0,
                }
            ],
            "source": "real",
        }
    )
    assert two_decided.startswith("This week: 2 fixes proposed, 1 of 2 decided")


def test_dry_run_prints_message_without_posting_to_slack(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_get_resp = MagicMock()
    fake_get_resp.raise_for_status.return_value = None
    fake_get_resp.json.return_value = {
        "proposed": 0,
        "decided": 0,
        "accepted_total": 0,
        "source": "real",
    }
    monkeypatch.setattr(requests, "get", MagicMock(return_value=fake_get_resp))
    mock_post = MagicMock()
    monkeypatch.setattr(requests, "post", mock_post)

    code = main(["--api-url", "http://backend:8000", "--dry-run"])

    assert code == 0
    assert "No fixes this week." in capsys.readouterr().out
    mock_post.assert_not_called()


def test_slack_failure_returns_nonzero_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_get_resp = MagicMock()
    fake_get_resp.raise_for_status.return_value = None
    fake_get_resp.json.return_value = {
        "proposed": 2,
        "decided": 2,
        "accepted_total": 2,
        "acceptance_rate_pct": 100.0,
        "error_type_stats": [
            {
                "error_type": "image_tag",
                "proposed": 2,
                "decided": 2,
                "accepted_total": 2,
                "acceptance_rate": 1.0,
                "acceptance_rate_pct": 100.0,
            }
        ],
        "source": "real",
    }
    monkeypatch.setattr(requests, "get", MagicMock(return_value=fake_get_resp))
    monkeypatch.setattr(
        requests,
        "post",
        MagicMock(side_effect=requests.ConnectionError("Slack unreachable")),
    )

    code = run_weekly_report(
        api_base_url="http://backend:8000",
        webhook_url="https://hooks.slack.com/services/test",
        dry_run=False,
    )
    assert code == 1


def test_missing_webhook_url_without_dry_run_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_get_resp = MagicMock()
    fake_get_resp.raise_for_status.return_value = None
    fake_get_resp.json.return_value = {"proposed": 0, "source": "real"}
    monkeypatch.setattr(requests, "get", MagicMock(return_value=fake_get_resp))

    code = run_weekly_report(
        api_base_url="http://backend:8000",
        webhook_url="",
        dry_run=False,
    )
    assert code == 1
