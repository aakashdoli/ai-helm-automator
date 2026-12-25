"""Streamlit page: AI Value dashboard (strictly separates real vs SAMPLE DATA)."""

from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv

from src.utils import fetch_github_pr_status

load_dotenv()


def get_api_base_url() -> str:
    return os.getenv("API_URL", "http://localhost:8000").rstrip("/")


def fetch_source_events(
    source: str,
    api_base_url: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch unfiltered events for one source ('real' or 'sample') to populate filter options."""
    base = (api_base_url or get_api_base_url()).rstrip("/")
    try:
        response = requests.get(f"{base}/api/events", params={"source": source}, timeout=15)
        response.raise_for_status()
        return response.json(), None
    except requests.RequestException as exc:
        return [], f"Could not load events from API ({base}): {exc}"


def fetch_metrics(
    *,
    source: str,
    team_name: str | None = None,
    model_name: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    api_base_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Fetch aggregated AI value metrics from the FastAPI backend."""
    base = (api_base_url or get_api_base_url()).rstrip("/")
    params: dict[str, str] = {"source": source}
    if team_name:
        params["team_name"] = team_name
    if model_name:
        params["model_name"] = model_name
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date

    try:
        response = requests.get(f"{base}/api/metrics", params=params, timeout=15)
        response.raise_for_status()
        return response.json(), None
    except requests.RequestException as exc:
        return None, f"Could not load metrics from API ({base}): {exc}"


def refresh_open_prs(
    events: list[dict[str, Any]],
    *,
    api_base_url: str | None = None,
    github_token: str | None = None,
    github_client: Any = None,
) -> dict[str, Any]:
    """Read each open PR from GitHub and save merged/closed status via PATCH /api/events/{id}/pr."""
    base = (api_base_url or get_api_base_url()).rstrip("/")
    open_pr_events = [
        e for e in events if e.get("pr_status") == "open" and e.get("pr_url")
    ]

    summary: dict[str, Any] = {
        "checked": len(open_pr_events),
        "updated": 0,
        "merged": 0,
        "closed": 0,
        "still_open": 0,
        "errors": [],
    }

    for event in open_pr_events:
        fix_id = event["fix_id"]
        pr_url = str(event["pr_url"])
        status, err = fetch_github_pr_status(
            pr_url,
            github_token=github_token,
            github_client=github_client,
        )
        if err or status is None:
            summary["errors"].append(f"{fix_id[:8]}: {err or 'unknown error'}")
            continue

        if status == "open":
            summary["still_open"] += 1
            continue

        try:
            resp = requests.patch(
                f"{base}/api/events/{fix_id}/pr",
                json={"pr_status": status},
                timeout=15,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            summary["errors"].append(f"{fix_id[:8]}: API update failed ({exc})")
            continue

        summary["updated"] += 1
        if status == "merged":
            summary["merged"] += 1
        elif status == "closed":
            summary["closed"] += 1

    return summary


def format_duration_seconds(seconds: float) -> str:
    """Format seconds into a short human-readable string."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rem = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m {int(round(rem))}s"
    hours, rem_min = divmod(minutes, 60)
    return f"{int(hours)}h {int(rem_min)}m"


def format_acceptance_kpi(metrics: dict[str, Any]) -> tuple[str, str]:
    """Return `(value, caption)` always showing the number of fixes behind the percentage."""
    decided = metrics.get("decided", 0)
    accepted_total = metrics.get("accepted_total", 0)
    pending = metrics.get("pending", 0)
    rate_pct = metrics.get("acceptance_rate_pct")
    if decided == 0 or rate_pct is None:
        return "N/A", f"0 decided ({pending} pending)"
    return f"{rate_pct:.1f}%", f"{accepted_total} of {decided} decided ({pending} pending)"


def format_review_time_kpi(metrics: dict[str, Any]) -> tuple[str, str]:
    median_s = metrics.get("median_review_time_seconds")
    included = metrics.get("included_review_time_count", 0)
    excluded = metrics.get("excluded_review_time_count", 0)
    if median_s is None:
        return "N/A", f"0 reviews <=30m ({excluded} >30m excluded)"
    return (
        format_duration_seconds(median_s),
        f"median of {included} ({excluded} >30m excluded)",
    )


def format_time_saved_kpi(metrics: dict[str, Any]) -> tuple[str, str]:
    if metrics.get("estimated_time_saved_status") != "measured":
        return "Not measured yet", "Set MANUAL_FIX_TIME_SECONDS"
    per_fix = metrics.get("estimated_time_saved_per_fix_seconds")
    total = metrics.get("estimated_total_time_saved_seconds")
    accepted_total = metrics.get("accepted_total", 0)
    if per_fix is None or total is None:
        return "N/A", "No accepted fixes with review time yet"
    return (
        f"{format_duration_seconds(per_fix)} / fix",
        f"Total {format_duration_seconds(total)} across {accepted_total} accepted fix(es)",
    )


def build_error_type_dataframe(metrics: dict[str, Any]) -> pd.DataFrame:
    rows = []
    for item in metrics.get("error_type_stats", []):
        decided = item["decided"]
        accepted = item["accepted_total"]
        pct = item["acceptance_rate_pct"]
        rows.append(
            {
                "Error Type": item["error_type"],
                "Proposed": item["proposed"],
                "Decided": decided,
                "Accepted": accepted,
                "Acceptance Rate (%)": pct if pct is not None else 0.0,
                "Acceptance Summary": (
                    f"{pct:.1f}% ({accepted}/{decided})" if pct is not None else "N/A (0/0)"
                ),
            }
        )
    return pd.DataFrame(rows)


def build_weekly_dataframe(metrics: dict[str, Any]) -> pd.DataFrame:
    weekly = metrics.get("fixes_per_week", [])
    if not weekly:
        return pd.DataFrame(columns=["Week", "Proposed", "Accepted", "Rejected", "Pending"])
    return pd.DataFrame(
        [
            {
                "Week": row["week"],
                "Proposed": row["proposed"],
                "Accepted": row["accepted_total"],
                "Rejected": row["rejected"],
                "Pending": row["pending"],
            }
            for row in weekly
        ]
    )


def build_reject_reasons_dataframe(metrics: dict[str, Any]) -> pd.DataFrame:
    counts = metrics.get("reject_reason_counts", {})
    total_rejected = metrics.get("rejected", 0)
    rows = []
    for reason, count in counts.items():
        pct = round((count / total_rejected) * 100, 1) if total_rejected > 0 else 0.0
        rows.append(
            {
                "Reject Reason": reason,
                "Count": count,
                "Share": f"{pct:.1f}% ({count}/{total_rejected})" if total_rejected > 0 else "0",
            }
        )
    return pd.DataFrame(rows)


def render_dashboard() -> None:
    st.set_page_config(page_title="AI Value — AI Helm Automator", layout="wide")
    st.title("AI Value Dashboard")

    with st.sidebar:
        st.header("Data Source")
        use_sample = st.toggle(
            "Show SAMPLE DATA",
            value=False,
            help="Real data is shown by default. Real and sample data are never mixed.",
        )

    source = "sample" if use_sample else "real"
    data_tag = " (SAMPLE DATA)" if use_sample else ""

    if use_sample:
        st.warning(
            "**SAMPLE DATA** — Viewing synthetic sample data (`source='sample'`). "
            "These numbers are for demonstration only and are never mixed with real usage data."
        )

    all_source_events, events_err = fetch_source_events(source)
    if events_err:
        st.error(events_err)
        return

    teams = sorted({e["team_name"] for e in all_source_events if e.get("team_name")})
    models = sorted({e["model_name"] for e in all_source_events if e.get("model_name")})
    dates = sorted(
        {str(e["created_at"])[:10] for e in all_source_events if e.get("created_at")}
    )

    with st.sidebar:
        st.header("Filters")
        selected_team = st.selectbox("Team", ["All teams"] + teams)
        selected_model = st.selectbox("Model", ["All models"] + models)

        start_date_str: str | None = None
        end_date_str: str | None = None
        if dates:
            min_d = date.fromisoformat(dates[0])
            max_d = date.fromisoformat(dates[-1])
            picked = st.date_input("Date range", value=(min_d, max_d), min_value=min_d, max_value=max_d)
            if isinstance(picked, tuple) and len(picked) == 2:
                start_date_str = picked[0].isoformat()
                end_date_str = picked[1].isoformat()
            elif isinstance(picked, date):
                start_date_str = picked.isoformat()
                end_date_str = picked.isoformat()

    metrics, metrics_err = fetch_metrics(
        source=source,
        team_name=None if selected_team == "All teams" else selected_team,
        model_name=None if selected_model == "All models" else selected_model,
        start_date=start_date_str,
        end_date=end_date_str,
    )
    if metrics_err or metrics is None:
        st.error(metrics_err or "Failed to load metrics.")
        return

    # Top-level KPIs (always display counts behind every percentage, without growth arrows).
    k1, k2, k3, k4 = st.columns([1.0, 1.15, 1.25, 1.5])
    with k1:
        st.metric(f"Fixes Proposed{data_tag}", str(metrics["proposed"]))
        st.caption(f"{metrics['decided']} decided | {metrics['pending']} pending")
    with k2:
        val, cap = format_acceptance_kpi(metrics)
        st.metric(f"Acceptance Rate{data_tag}", val)
        st.caption(cap)
    with k3:
        val, cap = format_review_time_kpi(metrics)
        st.metric(f"Median Review Time{data_tag}", val)
        st.caption(cap)
    with k4:
        val, cap = format_time_saved_kpi(metrics)
        st.metric(f"Estimated Time Saved{data_tag}", val)
        st.caption(cap)

    if metrics["proposed"] == 0:
        if use_sample:
            st.info(
                "No **SAMPLE DATA** found yet. Run `python scripts/seed_sample.py` "
                "to load synthetic sample events."
            )
        else:
            st.info(
                "No real usage data recorded yet. Analyze a service on the main page and "
                "click Accept, Edit, or Reject — or turn on **Show SAMPLE DATA** in the sidebar."
            )
        return

    st.divider()

    # Fixes per week: stack mutually exclusive outcomes so bar height == fixes proposed.
    st.subheader(f"Fixes per Week{data_tag}")
    weekly_df = build_weekly_dataframe(metrics)
    if not weekly_df.empty:
        st.bar_chart(weekly_df.set_index("Week")[["Accepted", "Rejected", "Pending"]])
        st.dataframe(weekly_df, use_container_width=True, hide_index=True)

    st.divider()

    # Most common error types & Acceptance rate per error type
    error_df = build_error_type_dataframe(metrics)
    c1, c2 = st.columns(2)
    with c1:
        st.subheader(f"Most Common Error Types{data_tag}")
        if not error_df.empty:
            st.bar_chart(error_df.set_index("Error Type")[["Proposed"]])
    with c2:
        st.subheader(f"Acceptance Rate by Error Type{data_tag}")
        decided_errors = error_df[error_df["Decided"] > 0] if not error_df.empty else error_df
        if not decided_errors.empty:
            weak_first = decided_errors.sort_values(
                by=["Acceptance Rate (%)", "Decided"], ascending=[True, False]
            )
            st.bar_chart(weak_first.set_index("Error Type")[["Acceptance Rate (%)"]])
            st.dataframe(
                weak_first[["Error Type", "Acceptance Summary", "Proposed"]],
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("No decided fixes yet for these filters.")

    st.divider()

    # Reject reasons
    st.subheader(f"Reject Reasons{data_tag}")
    reject_df = build_reject_reasons_dataframe(metrics)
    if metrics["rejected"] > 0:
        r1, r2 = st.columns(2)
        with r1:
            st.bar_chart(reject_df.set_index("Reject Reason")[["Count"]])
        with r2:
            st.dataframe(reject_df, use_container_width=True, hide_index=True)
    else:
        st.info(f"No rejected fixes in this view (0 of {metrics['decided']} decided).")

    st.divider()

    # PR Outcomes & Refresh PR Status
    st.subheader(f"Pull Request Outcomes{data_tag}")
    pr_counts = metrics.get("pr_status_counts", {})
    p1, p2, p3 = st.columns(3)
    with p1:
        st.metric(f"Open PRs{data_tag}", str(pr_counts.get("open", 0)))
    with p2:
        st.metric(f"Merged PRs{data_tag}", str(pr_counts.get("merged", 0)))
    with p3:
        st.metric(f"Closed (Not Merged){data_tag}", str(pr_counts.get("closed", 0)))

    if use_sample:
        st.caption("Refresh PR status is disabled in SAMPLE DATA mode.")
    else:
        if st.button("Refresh PR status"):
            with st.spinner("Checking open PRs on GitHub..."):
                summary = refresh_open_prs(all_source_events)
            if summary["checked"] == 0:
                st.info("No open PRs to refresh.")
            else:
                st.success(
                    f"Checked {summary['checked']} open PR(s): "
                    f"{summary['merged']} merged, {summary['closed']} closed, "
                    f"{summary['still_open']} still open."
                )
            for err in summary["errors"]:
                st.warning(err)
            if summary["updated"] > 0:
                st.rerun()


if __name__ == "__main__":
    render_dashboard()
