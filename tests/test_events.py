"""Tests for SQLite event tracking and AI value metric formulas."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from src.events import (
    MAX_REVIEW_TIME_SECONDS,
    REJECT_REASONS,
    EventStore,
    compute_metrics,
)


def test_compute_metrics_with_no_data() -> None:
    metrics = compute_metrics([])

    assert metrics["proposed"] == 0
    assert metrics["decided"] == 0
    assert metrics["pending"] == 0
    assert metrics["accepted"] == 0
    assert metrics["edited_then_accepted"] == 0
    assert metrics["accepted_total"] == 0
    assert metrics["rejected"] == 0
    assert metrics["acceptance_rate"] is None
    assert metrics["acceptance_rate_pct"] is None
    assert metrics["schema_pass_rate"] is None
    assert metrics["median_review_time_seconds"] is None
    assert metrics["included_review_time_count"] == 0
    assert metrics["excluded_review_time_count"] == 0
    assert metrics["estimated_time_saved_status"] == "not measured yet"
    assert metrics["estimated_time_saved_per_fix_seconds"] is None
    assert metrics["estimated_total_time_saved_seconds"] is None
    assert metrics["error_type_stats"] == []
    assert metrics["reject_reason_counts"] == {reason: 0 for reason in REJECT_REASONS}


def test_acceptance_rate_all_decision_types_and_pending_excluded(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.db")

    # 1 accepted, 1 edited_then_accepted, 2 rejected, 2 pending.
    e1 = store.record_fix(
        service_name="payment-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag", "resources_requests"],
        response_time_ms=420,
        token_count=310,
        passed_schema=True,
    )
    store.update_decision(
        e1["fix_id"],
        decision="accepted",
        review_time_seconds=40.0,
        pr_url="https://github.com/acme/repo/pull/1",
        pr_status="open",
    )

    e2 = store.record_fix(
        service_name="order-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["security_context"],
        response_time_ms=510,
        token_count=400,
        passed_schema=True,
    )
    store.update_decision(
        e2["fix_id"],
        decision="edited_then_accepted",
        review_time_seconds=80.0,
        pr_url="https://github.com/acme/repo/pull/2",
        pr_status="open",
    )

    e3 = store.record_fix(
        service_name="cart-service",
        team_name="checkout",
        model_name="gemini-3.5-flash-lite",
        error_types=["liveness_probe"],
        response_time_ms=390,
        token_count=280,
        passed_schema=True,
    )
    store.update_decision(
        e3["fix_id"],
        decision="rejected",
        reject_reason="wrong value",
        review_time_seconds=30.0,
    )

    e4 = store.record_fix(
        service_name="search-service",
        team_name="checkout",
        model_name="gemini-3.5-flash-lite",
        error_types=["liveness_probe", "security_context"],
        response_time_ms=600,
        token_count=450,
        passed_schema=True,
    )
    store.update_decision(
        e4["fix_id"],
        decision="rejected",
        reject_reason="unsafe",
        review_time_seconds=50.0,
    )

    # Two pending fixes should NOT affect acceptance rate denominator.
    store.record_fix(
        service_name="shipping-service",
        team_name="fulfillment",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag"],
        response_time_ms=300,
        token_count=220,
        passed_schema=True,
    )
    store.record_fix(
        service_name="auth-service",
        team_name="identity",
        model_name="gemini-3.5-flash-lite",
        error_types=["liveness_probe"],
        response_time_ms=700,
        token_count=None,
        passed_schema=False,
    )

    # Update PR statuses (merged and closed).
    merged = store.update_pr_status(e1["fix_id"], pr_status="merged")
    closed = store.update_pr_status(e2["fix_id"], pr_status="closed")
    assert merged is not None and merged["pr_status"] == "merged"
    assert closed is not None and closed["pr_status"] == "closed"

    events = store.list_events(source="real")
    metrics = compute_metrics(events, manual_fix_time_seconds=None)

    assert metrics["proposed"] == 6
    assert metrics["pending"] == 2
    assert metrics["accepted"] == 1
    assert metrics["edited_then_accepted"] == 1
    assert metrics["accepted_total"] == 2
    assert metrics["rejected"] == 2
    assert metrics["decided"] == 4
    # (1 + 1) / 4 = 0.5 -> 50.0%
    assert metrics["acceptance_rate"] == pytest.approx(0.5)
    assert metrics["acceptance_rate_pct"] == 50.0
    assert metrics["passed_schema_count"] == 5
    assert metrics["schema_pass_rate"] == pytest.approx(5 / 6)

    # Median of [30, 40, 50, 80] = 45.0 (average would be 50.0).
    assert metrics["median_review_time_seconds"] == 45.0
    assert metrics["included_review_time_count"] == 4
    assert metrics["excluded_review_time_count"] == 0

    # Manual fix time not set yet.
    assert metrics["estimated_time_saved_status"] == "not measured yet"
    assert metrics["estimated_time_saved_per_fix_seconds"] is None
    assert metrics["estimated_total_time_saved_seconds"] is None

    # Reject reasons and PR statuses tracked accurately.
    assert metrics["reject_reason_counts"] == {
        "wrong value": 1,
        "not needed": 0,
        "unsafe": 1,
        "other": 0,
    }
    assert metrics["pr_status_counts"] == {"open": 0, "merged": 1, "closed": 1}

    # Per-error-type acceptance rates.
    by_error = {row["error_type"]: row for row in metrics["error_type_stats"]}
    assert by_error["liveness_probe"]["proposed"] == 3
    assert by_error["liveness_probe"]["decided"] == 2
    assert by_error["liveness_probe"]["accepted_total"] == 0
    assert by_error["liveness_probe"]["acceptance_rate_pct"] == 0.0
    assert by_error["security_context"]["decided"] == 2
    assert by_error["security_context"]["accepted_total"] == 1
    assert by_error["security_context"]["acceptance_rate_pct"] == 50.0


def test_review_time_uses_median_and_excludes_over_30_minutes() -> None:
    # Include 20s, 30s, 40s, 1800s (exact 30-min boundary), exclude 1801s and 5400s.
    review_times = [20.0, 30.0, 40.0, float(MAX_REVIEW_TIME_SECONDS), 1801.0, 5400.0]
    events = [
        {
            "decision": "accepted",
            "passed_schema": True,
            "review_time_seconds": secs,
            "error_types": ["image_tag"],
            "reject_reason": None,
            "pr_status": "open",
        }
        for secs in review_times
    ]

    metrics = compute_metrics(events, manual_fix_time_seconds=300.0)

    # Included: [20, 30, 40, 1800] -> median is (30 + 40) / 2 = 35.0 (mean would be 472.5!).
    assert metrics["included_review_time_count"] == 4
    assert metrics["excluded_review_time_count"] == 2
    assert metrics["median_review_time_seconds"] == 35.0

    # Estimated time saved per accepted fix = 300 - 35 = 265s; 6 accepted fixes -> 1590s total.
    assert metrics["estimated_time_saved_status"] == "measured"
    assert metrics["estimated_time_saved_per_fix_seconds"] == 265.0
    assert metrics["estimated_total_time_saved_seconds"] == 265.0 * 6


def test_all_reviews_over_30_minutes_yields_none_median() -> None:
    events = [
        {
            "decision": "accepted",
            "passed_schema": True,
            "review_time_seconds": 2500.0,
            "error_types": ["resources"],
            "reject_reason": None,
            "pr_status": None,
        }
    ]
    metrics = compute_metrics(events, manual_fix_time_seconds=300.0)

    assert metrics["median_review_time_seconds"] is None
    assert metrics["included_review_time_count"] == 0
    assert metrics["excluded_review_time_count"] == 1
    assert metrics["estimated_time_saved_per_fix_seconds"] is None


def test_all_pending_fixes_has_none_acceptance_rate() -> None:
    events = [
        {
            "decision": "pending",
            "passed_schema": True,
            "review_time_seconds": None,
            "error_types": ["image_tag"],
            "reject_reason": None,
            "pr_status": None,
        }
    ]
    metrics = compute_metrics(events)

    assert metrics["proposed"] == 1
    assert metrics["pending"] == 1
    assert metrics["decided"] == 0
    assert metrics["acceptance_rate"] is None


def test_real_and_sample_sources_are_strictly_isolated(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.db")

    store.record_fix(
        service_name="payment-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag"],
        response_time_ms=300,
        token_count=200,
        passed_schema=True,
        source="real",
    )
    store.record_fix(
        service_name="demo-service",
        team_name="platform",
        model_name="gemini-3.8-flash",
        error_types=["resources"],
        response_time_ms=250,
        token_count=180,
        passed_schema=True,
        source="sample",
    )

    real_events = store.list_events(source="real")
    sample_events = store.list_events(source="sample")

    assert len(real_events) == 1
    assert real_events[0]["service_name"] == "payment-service"
    assert len(sample_events) == 1
    assert sample_events[0]["service_name"] == "demo-service"

    with pytest.raises(ValueError, match="Invalid source"):
        store.list_events(source="all")


def test_validation_rejects_bad_decisions_and_reasons(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.db")
    event = store.record_fix(
        service_name="cart-service",
        team_name="checkout",
        model_name="gemini-3.5-flash-lite",
        error_types=["resources"],
        response_time_ms=100,
        token_count=150,
        passed_schema=True,
    )

    with pytest.raises(ValueError, match="reject_reason"):
        store.update_decision(event["fix_id"], decision="rejected", reject_reason=None)

    with pytest.raises(ValueError, match="reject_reason"):
        store.update_decision(event["fix_id"], decision="rejected", reject_reason="bad reason")

    with pytest.raises(ValueError, match="only allowed"):
        store.update_decision(
            event["fix_id"], decision="accepted", reject_reason="wrong value"
        )

    with pytest.raises(ValueError, match="negative"):
        store.update_decision(event["fix_id"], decision="accepted", review_time_seconds=-5.0)

    # All four canonical reject reasons work.
    for reason in REJECT_REASONS:
        updated = store.update_decision(
            event["fix_id"], decision="rejected", reject_reason=reason, review_time_seconds=12.5
        )
        assert updated is not None
        assert updated["reject_reason"] == reason


def test_database_schema_does_not_store_yaml_secrets_or_personal_names(tmp_path: Path) -> None:
    db_file = tmp_path / "events.db"
    EventStore(db_file)

    with sqlite3.connect(str(db_file)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(fix_events)").fetchall()}

    forbidden_fragments = ("yaml", "secret", "password", "token_value", "user_name", "email", "author")
    for col in columns:
        for fragment in forbidden_fragments:
            assert fragment not in col.lower()
