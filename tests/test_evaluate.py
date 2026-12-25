"""Tests for the repeatable evaluation script (scripts/evaluate.py)."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.evaluate import run_evaluation


def test_evaluate_script_runs_12_services_in_temp_db_and_saves_json(tmp_path: Path) -> None:
    out_file = tmp_path / "eval_report.json"

    report = run_evaluation(use_fake_ai=True, output_path=out_file)

    assert out_file.exists()
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["model_name"] == "fake-ai"
    assert loaded["use_fake_ai"] is True
    assert loaded["total_services"] == 12
    assert loaded["summary"]["already_compliant_total"] == 2
    assert loaded["summary"]["already_compliant_skipped_ai"] == 2
    assert loaded["summary"]["non_compliant_total"] == 10
    assert loaded["summary"]["completed_ok"] == 10
    assert report["summary"] == loaded["summary"]
