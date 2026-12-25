"""Streamlit page: Copilot-Style Usage Metrics Report (SAMPLE DATA ONLY).

Follows GitHub's Copilot usage metrics NDJSON export structure:
- `users-1-day`: `code_generation_activity_count` (shown) & `code_acceptance_activity_count` (accepted)
- `user-teams-1-day`: joined on `(day, user_id)` to aggregate metrics by team.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
import streamlit as st

USERS_NDJSON = PROJECT_ROOT / "data" / "copilot_sample_users.ndjson"
TEAMS_NDJSON = PROJECT_ROOT / "data" / "copilot_sample_user_teams.ndjson"


def load_ndjson(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if clean:
            records.append(json.loads(clean))
    return records


def aggregate_copilot_by_team(
    user_records: list[dict[str, Any]],
    team_records: list[dict[str, Any]],
) -> pd.DataFrame:
    """Join per-user usage NDJSON with user-teams NDJSON on (day, user_id) per GitHub's format."""
    team_map: dict[tuple[str, int], str] = {
        (str(row["day"]), int(row["user_id"])): str(row["team_slug"])
        for row in team_records
    }

    buckets: dict[str, dict[str, int]] = {}
    for row in user_records:
        key = (str(row["day"]), int(row["user_id"]))
        team = team_map.get(key, "unassigned")
        bucket = buckets.setdefault(team, {"shown": 0, "accepted": 0, "user_days": 0})
        bucket["shown"] += int(row.get("code_generation_activity_count", 0))
        bucket["accepted"] += int(row.get("code_acceptance_activity_count", 0))
        bucket["user_days"] += 1

    rows = []
    for team, stats in sorted(buckets.items()):
        shown = stats["shown"]
        accepted = stats["accepted"]
        not_accepted = max(0, shown - accepted)
        rate = round((accepted / shown) * 100, 1) if shown > 0 else 0.0
        rows.append(
            {
                "Team (SAMPLE DATA)": team,
                "Suggestions Shown (SAMPLE DATA)": shown,
                "Suggestions Accepted (SAMPLE DATA)": accepted,
                "Not Accepted (SAMPLE DATA)": not_accepted,
                "Acceptance Rate % (SAMPLE DATA)": rate,
                "Summary (SAMPLE DATA)": f"{rate:.1f}% ({accepted}/{shown})",
            }
        )

    return pd.DataFrame(rows)


def render_page() -> None:
    st.set_page_config(page_title="Copilot-Style Report (SAMPLE DATA)", layout="wide")
    st.title("Copilot-Style Usage Report — SAMPLE DATA")

    st.warning(
        "**SAMPLE DATA ONLY** — Every number on this page comes from synthetic NDJSON files "
        "(`data/copilot_sample_users.ndjson` and `data/copilot_sample_user_teams.ndjson`) "
        "modeled after GitHub's Copilot usage metrics export format (`users-1-day` joined with "
        "`user-teams-1-day`). None of this is real organization data."
    )

    users = load_ndjson(USERS_NDJSON)
    teams = load_ndjson(TEAMS_NDJSON)
    df = aggregate_copilot_by_team(users, teams)

    total_shown = int(df["Suggestions Shown (SAMPLE DATA)"].sum()) if not df.empty else 0
    total_accepted = int(df["Suggestions Accepted (SAMPLE DATA)"].sum()) if not df.empty else 0
    overall_rate = round((total_accepted / total_shown) * 100, 1) if total_shown > 0 else 0.0

    k1, k2, k3 = st.columns(3)
    with k1:
        st.metric("Suggestions Shown (SAMPLE DATA)", str(total_shown))
    with k2:
        st.metric("Suggestions Accepted (SAMPLE DATA)", str(total_accepted))
    with k3:
        st.metric("Overall Acceptance Rate (SAMPLE DATA)", f"{overall_rate:.1f}%")
        st.caption(f"{total_accepted} of {total_shown} shown (SAMPLE DATA)")

    st.divider()
    st.subheader("Suggestions Shown vs. Accepted per Team (SAMPLE DATA)")
    # Stack mutually exclusive counts so each bar's height equals Suggestions Shown.
    chart_df = df.set_index("Team (SAMPLE DATA)")[
        ["Suggestions Accepted (SAMPLE DATA)", "Not Accepted (SAMPLE DATA)"]
    ]
    st.bar_chart(chart_df)

    st.subheader("Team Breakdown Table (SAMPLE DATA)")
    st.dataframe(df, use_container_width=True, hide_index=True)


if __name__ == "__main__":
    render_page()
