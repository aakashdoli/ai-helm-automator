"""FastAPI backend for Helm values schema compliance and AI patching."""

from __future__ import annotations

import json
from typing import Any

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.ai_client import (
    AIClient,
    AIConfigurationError,
    AIFixResponse,
    AIResponseError,
    GeminiAIClient,
    get_default_model,
)
from src.compliance import (
    ValidationIssue,
    dump_yaml,
    get_failed_paths,
    parse_schema,
    parse_yaml,
    safe_merge,
    validate_values,
)
from src.secrets import mask_secrets, unmask_secrets

load_dotenv()

app = FastAPI(
    title="AI Helm Automator Engine",
    description="API for validating Helm values against JSON Schema and generating safe AI patches.",
)


def get_ai_client() -> AIClient:
    """Dependency provider for the AI client (overridable in tests)."""
    return GeminiAIClient()


class AnalyzeRequest(BaseModel):
    yaml_content: str
    schema_content: str
    model_name: str | None = Field(default=None)


class AnalyzeResponse(BaseModel):
    status: str
    compliant: bool
    ai_called: bool
    retries: int
    model_name: str | None = None
    patch: dict[str, Any]
    fixed_yaml: str
    reasoning: str
    errors_before: list[dict[str, Any]]
    errors_after: list[dict[str, Any]]
    secrets_masked: int = 0


def _build_prompt(
    masked_yaml: str,
    schema_content: str,
    issues: list[ValidationIssue],
    retry_errors: list[ValidationIssue] | None = None,
) -> str:
    response_schema = json.dumps(AIFixResponse.model_json_schema(), indent=2)
    issue_lines = "\n".join(
        f"- [{issue.error_type}] at '{issue.path_str}': {issue.message}" for issue in issues
    )

    retry_section = ""
    if retry_errors:
        retry_lines = "\n".join(
            f"- [{issue.error_type}] at '{issue.path_str}': {issue.message}"
            for issue in retry_errors
        )
        retry_section = (
            "\nPREVIOUS ATTEMPT FAILED SCHEMA VALIDATION.\n"
            "Fix ALL remaining validation errors below:\n"
            f"{retry_lines}\n"
        )

    return (
        "You are a Platform / Kubernetes Engineer.\n"
        "The Helm values.yaml below failed JSON Schema validation.\n\n"
        "VALIDATION ERRORS TO FIX:\n"
        f"{issue_lines}\n"
        f"{retry_section}\n"
        "RULES:\n"
        "1. Return ONLY a JSON patch dictionary containing missing fields or replacements for fields that failed validation.\n"
        "2. Do NOT modify valid existing values or placeholders like __REDACTED_SECRET_1__.\n"
        "3. Use sensible, safe Kubernetes defaults (non-root user >= 1000, pinned image tags, realistic CPU/memory requests and limits, HTTP probes).\n"
        "4. Return a valid JSON object matching this exact JSON Schema:\n"
        f"{response_schema}\n\n"
        "CURRENT VALUES YAML:\n"
        f"{masked_yaml}\n\n"
        "TARGET JSON SCHEMA:\n"
        f"{schema_content}\n"
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness check: confirms the API process is running."""
    return {"status": "ok"}


@app.get("/readyz")
def readyz(ai_client: AIClient = Depends(get_ai_client)) -> dict[str, Any]:
    """Readiness check: confirms the API is ready and reports configuration status."""
    return {
        "status": "ready",
        "ai_configured": ai_client.is_configured(),
        "default_model": get_default_model(),
    }


@app.post("/api/analyze", response_model=AnalyzeResponse)
def analyze_helm(
    request: AnalyzeRequest,
    ai_client: AIClient = Depends(get_ai_client),
) -> AnalyzeResponse:
    """Validate Helm values against JSON Schema and, if non-compliant, generate a validated AI patch."""
    try:
        current_values = parse_yaml(request.yaml_content)
        schema = parse_schema(request.schema_content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    errors_before = validate_values(current_values, schema)

    # Already compliant: skip calling the AI completely.
    if not errors_before:
        return AnalyzeResponse(
            status="already_compliant",
            compliant=True,
            ai_called=False,
            retries=0,
            model_name=None,
            patch={},
            fixed_yaml=dump_yaml(current_values),
            reasoning="Configuration already complies with the schema. No changes needed.",
            errors_before=[],
            errors_after=[],
            secrets_masked=0,
        )

    model_name = (request.model_name or "").strip() or get_default_model()
    masked_values, secret_map = mask_secrets(current_values)
    masked_yaml = dump_yaml(masked_values)
    failed_paths = get_failed_paths(errors_before)

    ai_response: AIFixResponse | None = None
    merged_masked: dict[str, Any] = masked_values
    errors_after: list[ValidationIssue] = errors_before
    retries = 0

    for attempt in range(2):
        retry_errors = errors_after if attempt > 0 else None
        prompt = _build_prompt(
            masked_yaml=masked_yaml,
            schema_content=request.schema_content,
            issues=errors_before,
            retry_errors=retry_errors,
        )

        try:
            ai_response = ai_client.generate_fix(prompt=prompt, model_name=model_name)
        except AIConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AIResponseError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        merged_masked = safe_merge(masked_values, ai_response.patch, failed_paths=failed_paths)
        errors_after = validate_values(merged_masked, schema)

        if not errors_after:
            break
        if attempt == 0:
            retries = 1

    if errors_after or ai_response is None:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "AI patch failed schema validation after retry.",
                "errors_after": [issue.to_dict() for issue in errors_after],
            },
        )

    restored_values = unmask_secrets(merged_masked, secret_map)

    return AnalyzeResponse(
        status="fixed",
        compliant=True,
        ai_called=True,
        retries=retries,
        model_name=model_name,
        patch=ai_response.patch,
        fixed_yaml=dump_yaml(restored_values),
        reasoning=ai_response.reasoning,
        errors_before=[issue.to_dict() for issue in errors_before],
        errors_after=[],
        secrets_masked=len(secret_map),
    )
