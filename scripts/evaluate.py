"""Repeatable evaluation script across all example microservices.

Runs every `microservices/*/values.yaml` through POST /api/analyze using an isolated
temporary SQLite database (never touches your real events.db) and writes a JSON report
into `docs/evaluation/`.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv
from fastapi.testclient import TestClient

from src.ai_client import (
    FAKE_AI_MODEL_NAME,
    DeterministicFakeAIClient,
    GeminiAIClient,
    get_default_model,
)
from src.api import app, get_ai_client, get_event_store
from src.compliance import (
    PLACEHOLDER_RELEASE_TAG,
    parse_schema,
    parse_yaml,
    validate_values,
)
from src.events import EventStore

load_dotenv()

DEFAULT_SCHEMA_PATH = PROJECT_ROOT / "data" / "schema.json"
DEFAULT_SERVICES_DIR = PROJECT_ROOT / "microservices"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "docs" / "evaluation"


def run_evaluation(
    *,
    model_name: str | None = None,
    use_fake_ai: bool = False,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
    services_dir: Path = DEFAULT_SERVICES_DIR,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Run all example services against /api/analyze in a temporary DB and save JSON."""
    schema_text = schema_path.read_text(encoding="utf-8")
    schema = parse_schema(schema_text)
    service_files = sorted(services_dir.glob("*/values.yaml"))

    effective_model = FAKE_AI_MODEL_NAME if use_fake_ai else (model_name or get_default_model())
    ai_client = DeterministicFakeAIClient() if use_fake_ai else GeminiAIClient()

    results: list[dict[str, Any]] = []
    previous_overrides = dict(app.dependency_overrides)

    try:
        with tempfile.TemporaryDirectory(prefix="ai_helm_eval_") as tmp_dir:
            temp_store = EventStore(Path(tmp_dir) / "eval_events.db")
            app.dependency_overrides[get_event_store] = lambda: temp_store
            app.dependency_overrides[get_ai_client] = lambda: ai_client
            client = TestClient(app)

            for svc_file in service_files:
                service_name = svc_file.parent.name
                yaml_text = svc_file.read_text(encoding="utf-8")
                original_values = parse_yaml(yaml_text)
                initial_issues = validate_values(original_values, schema)
                initial_error_types = sorted({issue.error_type for issue in initial_issues})

                resp = client.post(
                    "/api/analyze",
                    json={
                        "yaml_content": yaml_text,
                        "schema_content": schema_text,
                        "model_name": effective_model,
                        "service_name": service_name,
                        "team_name": "eval",
                        "source": "test",
                    },
                )
                body = resp.json()

                if resp.status_code != 200:
                    results.append(
                        {
                            "service_name": service_name,
                            "initial_error_types": initial_error_types,
                            "http_status": resp.status_code,
                            "status": "error",
                            "ai_called": True,
                            "retries": None,
                            "response_time_ms": None,
                            "token_count": None,
                            "image_tag": None,
                            "liveness_probe": None,
                            "readiness_probe": None,
                            "resources": None,
                            "security_context": None,
                            "error_detail": body.get("detail"),
                        }
                    )
                    continue

                fixed_values = parse_yaml(body["fixed_yaml"])
                results.append(
                    {
                        "service_name": service_name,
                        "initial_error_types": initial_error_types,
                        "http_status": resp.status_code,
                        "status": body["status"],
                        "ai_called": body["ai_called"],
                        "retries": body["retries"],
                        "response_time_ms": body.get("response_time_ms"),
                        "token_count": body.get("token_count"),
                        "has_placeholder": body.get("has_placeholder", False),
                        "image_tag": fixed_values.get("image", {}).get("tag"),
                        "liveness_probe": fixed_values.get("livenessProbe", {}).get("httpGet"),
                        "readiness_probe": fixed_values.get("readinessProbe", {}).get("httpGet"),
                        "resources": fixed_values.get("resources"),
                        "security_context": fixed_values.get("securityContext"),
                        "error_detail": None,
                    }
                )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)

    already_compliant = [r for r in results if not r["initial_error_types"]]
    non_compliant = [r for r in results if r["initial_error_types"]]
    completed_ok = [r for r in non_compliant if r["http_status"] == 200 and r["status"] == "fixed"]
    first_try_pass = [r for r in completed_ok if r["retries"] == 0]
    image_tag_cases = [r for r in non_compliant if "image_tag" in r["initial_error_types"]]
    image_tag_placeholder = [
        r for r in image_tag_cases if r.get("image_tag") == PLACEHOLDER_RELEASE_TAG
    ]
    sec_ctx_cases = [r for r in non_compliant if "security_context" in r["initial_error_types"]]
    sec_ctx_uid_1000 = [
        r
        for r in sec_ctx_cases
        if isinstance(r.get("security_context"), dict)
        and r["security_context"].get("runAsUser") == 1000
    ]

    latencies = [r["response_time_ms"] for r in completed_ok if r["response_time_ms"] is not None]
    tokens = [r["token_count"] for r in completed_ok if r["token_count"] is not None]

    now = datetime.now(timezone.utc)
    report: dict[str, Any] = {
        "timestamp_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_name": effective_model,
        "use_fake_ai": use_fake_ai,
        "total_services": len(results),
        "summary": {
            "already_compliant_total": len(already_compliant),
            "already_compliant_skipped_ai": sum(
                1 for r in already_compliant if r["ai_called"] is False
            ),
            "non_compliant_total": len(non_compliant),
            "completed_ok": len(completed_ok),
            "api_errors": len(non_compliant) - len(completed_ok),
            "first_try_schema_pass": len(first_try_pass),
            "image_tag_cases": len(image_tag_cases),
            "image_tag_used_placeholder": len(image_tag_placeholder),
            "security_context_cases": len(sec_ctx_cases),
            "security_context_uid_1000": len(sec_ctx_uid_1000),
            "median_response_time_ms": (
                round(statistics.median(latencies), 1) if latencies else None
            ),
            "median_token_count": round(statistics.median(tokens), 1) if tokens else None,
        },
        "results": results,
    }

    if output_path is None:
        DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y-%m-%dT%H%M%SZ")
        safe_model = effective_model.replace("/", "-")
        output_path = DEFAULT_OUTPUT_DIR / f"{stamp}-{safe_model}.json"
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    report["output_path"] = str(output_path)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run repeatable compliance evaluation across all example microservices."
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Gemini model name (defaults to GEMINI_MODEL or gemini-3.5-flash-lite).",
    )
    parser.add_argument(
        "--fake-ai",
        action="store_true",
        help="Use the deterministic fake AI client (runs offline without a Gemini key).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path for the JSON output file (default: docs/evaluation/<timestamp>-<model>.json).",
    )
    args = parser.parse_args(argv)

    report = run_evaluation(
        model_name=args.model,
        use_fake_ai=args.fake_ai,
        output_path=Path(args.output) if args.output else None,
    )
    summary = report["summary"]
    print(
        f"Evaluation complete ({report['model_name']}): "
        f"{summary['completed_ok']}/{summary['non_compliant_total']} non-compliant fixed, "
        f"{summary['already_compliant_skipped_ai']}/{summary['already_compliant_total']} compliant skipped AI. "
        f"Saved to {report['output_path']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
