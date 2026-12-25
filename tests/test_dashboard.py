"""Tests for the AI Value dashboard helpers and sample seed script."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from scripts.seed_sample import seed_sample_events
from src.events import EventStore, compute_metrics

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_dashboard_module():
    path = PROJECT_ROOT / "src" / "pages" / "1_AI_Value.py"
    spec = importlib.util.spec_from_file_location("ai_value_page", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_sample_script_creates_only_sample_data_and_preserves_real(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    store = EventStore(db_path)

    # Insert one real event first.
    store.record_fix(
        service_name="real-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag"],
        response_time_ms=250,
        token_count=200,
        passed_schema=True,
        source="real",
    )

    seeded_count = seed_sample_events(db_path=db_path, reset=True)
    assert seeded_count >= 20

    # Real event is untouched; sample events are isolated.
    real_events = store.list_events(source="real")
    sample_events = store.list_events(source="sample")
    assert len(real_events) == 1
    assert real_events[0]["service_name"] == "real-service"
    assert len(sample_events) == seeded_count
    assert all(e["source"] == "sample" for e in sample_events)

    # Re-running with reset=True stays idempotent and keeps real event.
    seeded_again = seed_sample_events(db_path=db_path, reset=True)
    assert seeded_again == seeded_count
    assert len(store.list_events(source="sample")) == seeded_count
    assert len(store.list_events(source="real")) == 1


def test_dashboard_helpers_work_with_no_data_real_data_and_sample_data(tmp_path: Path) -> None:
    dash = _load_dashboard_module()
    db_path = tmp_path / "events.db"
    store = EventStore(db_path)

    # 1. No data
    empty_metrics = compute_metrics([])
    assert dash.format_acceptance_kpi(empty_metrics) == ("N/A", "0 decided (0 pending)")
    assert dash.format_review_time_kpi(empty_metrics) == ("N/A", "0 reviews <=30m (0 >30m excluded)")
    assert dash.format_time_saved_kpi(empty_metrics)[0] == "Not measured yet"
    assert dash.build_weekly_dataframe(empty_metrics).empty
    assert dash.build_error_type_dataframe(empty_metrics).empty

    # 2. Real data (1 accepted fix)
    e = store.record_fix(
        service_name="payment-service",
        team_name="payments",
        model_name="gemini-3.5-flash-lite",
        error_types=["image_tag"],
        response_time_ms=300,
        token_count=210,
        passed_schema=True,
        source="real",
    )
    store.update_decision(e["fix_id"], decision="accepted", review_time_seconds=45.0)
    real_metrics = compute_metrics(store.list_events(source="real"), manual_fix_time_seconds=300.0)
    assert dash.format_acceptance_kpi(real_metrics) == ("100.0%", "1 of 1 decided (0 pending)")
    assert "45.0s" in dash.format_review_time_kpi(real_metrics)[0]
    assert "4m 15s / fix" == dash.format_time_saved_kpi(real_metrics)[0]
    assert len(dash.build_weekly_dataframe(real_metrics)) == 1

    # 3. Sample data
    seed_sample_events(db_path=db_path, reset=True)
    sample_metrics = compute_metrics(store.list_events(source="sample"))
    val, cap = dash.format_acceptance_kpi(sample_metrics)
    assert "%" in val
    assert "of" in cap and "decided" in cap
    assert sample_metrics["excluded_review_time_count"] == 1
    assert len(dash.build_weekly_dataframe(sample_metrics)) >= 4
    err_df = dash.build_error_type_dataframe(sample_metrics)
    assert not err_df.empty
    assert "Acceptance Summary" in err_df.columns
    rej_df = dash.build_reject_reasons_dataframe(sample_metrics)
    assert rej_df["Count"].sum() == sample_metrics["rejected"]


def test_weekly_stacked_outcomes_equal_proposed_without_double_counting(tmp_path: Path) -> None:
    dash = _load_dashboard_module()
    db_path = tmp_path / "events.db"
    seed_sample_events(db_path=db_path, reset=True)
    store = EventStore(db_path)

    metrics = compute_metrics(store.list_events(source="sample"))
    weekly_df = dash.build_weekly_dataframe(metrics)

    assert list(weekly_df.columns) == ["Week", "Proposed", "Accepted", "Rejected", "Pending"]
    # Each stacked bar (Accepted + Rejected + Pending) must equal Proposed for that week.
    stacked_totals = weekly_df["Accepted"] + weekly_df["Rejected"] + weekly_df["Pending"]
    assert (stacked_totals == weekly_df["Proposed"]).all()
    assert int(stacked_totals.sum()) == metrics["proposed"] == 27


def test_refresh_open_prs_updates_merged_and_closed_via_patch_api(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import requests

    dash = _load_dashboard_module()

    events = [
        {
            "fix_id": "fix-merged",
            "pr_status": "open",
            "pr_url": "https://github.com/acme/repo/pull/10",
        },
        {
            "fix_id": "fix-closed",
            "pr_status": "open",
            "pr_url": "https://github.com/acme/repo/pull/11",
        },
        {
            "fix_id": "fix-still-open",
            "pr_status": "open",
            "pr_url": "https://github.com/acme/repo/pull/12",
        },
        {
            "fix_id": "fix-already-merged",
            "pr_status": "merged",
            "pr_url": "https://github.com/acme/repo/pull/9",
        },
    ]

    prs = {
        10: SimpleNamespace(merged=True, state="closed"),
        11: SimpleNamespace(merged=False, state="closed"),
        12: SimpleNamespace(merged=False, state="open"),
    }
    repo = MagicMock()
    repo.get_pull.side_effect = lambda num: prs[num]
    gh = MagicMock()
    gh.get_repo.return_value = repo

    patch_calls: list[tuple[str, dict]] = []

    def fake_patch(url, json=None, timeout=None):
        patch_calls.append((url, json))
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        return resp

    monkeypatch.setattr(requests, "patch", fake_patch)

    summary = dash.refresh_open_prs(
        events,
        api_base_url="http://backend:8000",
        github_client=gh,
    )

    assert summary["checked"] == 3
    assert summary["updated"] == 2
    assert summary["merged"] == 1
    assert summary["closed"] == 1
    assert summary["still_open"] == 1
    assert summary["errors"] == []
    assert patch_calls == [
        ("http://backend:8000/api/events/fix-merged/pr", {"pr_status": "merged"}),
        ("http://backend:8000/api/events/fix-closed/pr", {"pr_status": "closed"}),
    ]
