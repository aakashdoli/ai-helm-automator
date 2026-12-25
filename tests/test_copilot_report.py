"""Tests for the Copilot-style SAMPLE DATA NDJSON join and per-team aggregation."""

from __future__ import annotations

import importlib.util
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _load_copilot_page():
    path = PROJECT_ROOT / "src" / "pages" / "2_Copilot_Sample_Report.py"
    spec = importlib.util.spec_from_file_location("copilot_sample_page", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_copilot_sample_ndjson_joins_by_team_and_computes_acceptance() -> None:
    page = _load_copilot_page()
    users = page.load_ndjson(page.USERS_NDJSON)
    teams = page.load_ndjson(page.TEAMS_NDJSON)

    assert len(users) == 10
    assert len(teams) == 10
    assert all(row.get("sample_data") is True for row in users)

    df = page.aggregate_copilot_by_team(users, teams)
    by_team = df.set_index("Team (SAMPLE DATA)")

    # payments: user 101 (42/18 + 38/17) + user 105 (30/12 + 25/10) = 135 shown, 57 accepted
    assert by_team.loc["payments", "Suggestions Shown (SAMPLE DATA)"] == 135
    assert by_team.loc["payments", "Suggestions Accepted (SAMPLE DATA)"] == 57
    assert by_team.loc["payments", "Acceptance Rate % (SAMPLE DATA)"] == 42.2

    # checkout: user 103 (50/15 + 45/14) = 95 shown, 29 accepted -> 30.5%
    assert by_team.loc["checkout", "Suggestions Shown (SAMPLE DATA)"] == 95
    assert by_team.loc["checkout", "Suggestions Accepted (SAMPLE DATA)"] == 29
    assert by_team.loc["checkout", "Not Accepted (SAMPLE DATA)"] == 66
    assert by_team.loc["checkout", "Acceptance Rate % (SAMPLE DATA)"] == 30.5

    # Stacked chart columns (Accepted + Not Accepted) must equal Suggestions Shown for every team.
    stacked = df["Suggestions Accepted (SAMPLE DATA)"] + df["Not Accepted (SAMPLE DATA)"]
    assert (stacked == df["Suggestions Shown (SAMPLE DATA)"]).all()
