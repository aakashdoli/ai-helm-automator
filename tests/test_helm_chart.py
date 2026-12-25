"""Tests validating our own Helm chart against our compliance schema and Helm CLI."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from src.compliance import parse_schema, parse_yaml, validate_values

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHART_DIR = PROJECT_ROOT / "charts" / "ai-helm-automator"
SCHEMA_PATH = PROJECT_ROOT / "data" / "schema.json"


def test_helm_chart_values_pass_our_own_compliance_schema() -> None:
    schema = parse_schema(SCHEMA_PATH.read_text(encoding="utf-8"))
    chart_values = parse_yaml((CHART_DIR / "values.yaml").read_text(encoding="utf-8"))

    backend_issues = validate_values(chart_values["backend"], schema)
    frontend_issues = validate_values(chart_values["frontend"], schema)

    assert backend_issues == [], f"Backend chart values failed schema: {backend_issues}"
    assert frontend_issues == [], f"Frontend chart values failed schema: {frontend_issues}"

    # SQLite requires single-writer backend.
    assert chart_values["backend"]["replicaCount"] == 1
    # Never expose publicly without auth.
    assert chart_values["backend"]["service"]["type"] == "ClusterIP"
    assert chart_values["frontend"]["service"]["type"] == "ClusterIP"


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm CLI not installed")
def test_helm_lint_and_template_render_expected_resources() -> None:
    lint = subprocess.run(
        ["helm", "lint", str(CHART_DIR)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr

    rendered = subprocess.run(
        ["helm", "template", "ai-helm-automator", str(CHART_DIR)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert rendered.returncode == 0, rendered.stderr

    docs = [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]
    kinds = [doc["kind"] for doc in docs]

    assert "ConfigMap" in kinds
    assert "PersistentVolumeClaim" in kinds
    assert "CronJob" in kinds
    assert kinds.count("Deployment") == 2
    assert kinds.count("Service") == 2
    assert "Ingress" not in kinds

    cronjob = next(d for d in docs if d["kind"] == "CronJob")
    assert cronjob["spec"]["schedule"] == "0 8 * * 1"
    assert (
        cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["securityContext"][
            "runAsNonRoot"
        ]
        is True
    )

    backend_dep = next(
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"].endswith("-backend")
    )
    assert backend_dep["spec"]["replicas"] == 1
    assert backend_dep["spec"]["strategy"]["type"] == "Recreate"
    assert backend_dep["spec"]["template"]["spec"]["securityContext"]["runAsNonRoot"] is True
