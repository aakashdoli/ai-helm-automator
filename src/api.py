"""FastAPI backend for Helm values schema compliance, AI patching, and usage tracking."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from src.ai_client import (
    FAKE_AI_MODEL_NAME,
    AIClient,
    AIConfigurationError,
    AIFixResponse,
    AIGenerationResult,
    AIResponseError,
    DeterministicFakeAIClient,
    GeminiAIClient,
    get_default_model,
)
from src.compliance import (
    ValidationIssue,
    dump_yaml,
    find_placeholders,
    get_failed_paths,
    parse_schema,
    parse_yaml,
    safe_merge,
    validate_candidate_yaml,
    validate_values,
)
from src.events import (
    DecisionConflictError,
    EventStore,
    compute_metrics,
    get_manual_fix_time_seconds,
)
from src.secrets import mask_secrets, unmask_secrets

load_dotenv()

app = FastAPI(
    title="AI Helm Automator Engine",
    description=(
        "API for validating Helm values against JSON Schema, generating safe AI patches, "
        "and tracking AI usage metrics."
    ),
)


def get_ai_client() -> AIClient:
    """Dependency provider for the AI client (overridable in tests)."""
    if os.getenv("USE_FAKE_AI", "").strip().lower() in ("1", "true", "yes"):
        return DeterministicFakeAIClient()
    return GeminiAIClient()


def get_event_store() -> EventStore:
    """Dependency provider for SQLite event storage (overridable in tests)."""
    return EventStore()


class AnalyzeRequest(BaseModel):
    yaml_content: str
    schema_content: str
    model_name: str | None = Field(default=None)
    service_name: str = Field(default="unknown")
    team_name: str = Field(default="platform")
    source: str = Field(default="real")


class AnalyzeResponse(BaseModel):
    fix_id: str | None = None
    status: str
    compliant: bool
    ai_called: bool
    retries: int
    model_name: str | None = None
    source: str | None = None
    patch: dict[str, Any]
    fixed_yaml: str
    reasoning: str
    errors_before: list[dict[str, Any]]
    errors_after: list[dict[str, Any]]
    secrets_masked: int = 0
    response_time_ms: int | None = None
    token_count: int | None = None
    has_placeholder: bool = False


class ValidateRequest(BaseModel):
    yaml_content: str
    schema_content: str


class ValidateResponse(BaseModel):
    valid: bool
    has_placeholder: bool
    errors: list[dict[str, Any]]


class DecisionRequest(BaseModel):
    decision: str
    review_time_seconds: float | None = Field(default=None)
    reject_reason: str | None = Field(default=None)
    pr_url: str | None = Field(default=None)
    pr_status: str | None = Field(default=None)


class PRStatusUpdateRequest(BaseModel):
    pr_status: str
    pr_url: str | None = Field(default=None)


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
        "3. Use sensible, safe Kubernetes defaults: standardize securityContext to runAsNonRoot: true and runAsUser: 1000, keep resource requests <= limits, and match HTTP probe ports to any existing probe or service port in the YAML.\n"
        "4. When replacing a forbidden image.tag such as 'latest', NEVER invent a fake version like 'v1.0.0'; instead set image.tag to 'REPLACE_WITH_RELEASE_TAG' and explicitly remind the reviewer in reasoning to pin a real release tag from the registry before merging.\n"
        "5. Return a valid JSON object matching this exact JSON Schema:\n"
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
def readyz(
    ai_client: AIClient = Depends(get_ai_client),
    event_store: EventStore = Depends(get_event_store),
) -> dict[str, Any]:
    """Readiness check: confirms the API and SQLite store are ready."""
    event_store.init_db()
    return {
        "status": "ready",
        "ai_configured": ai_client.is_configured(),
        "default_model": get_default_model(),
        "db_ready": True,
    }


@app.post("/api/analyze", response_model=AnalyzeResponse)
def analyze_helm(
    request: AnalyzeRequest,
    ai_client: AIClient = Depends(get_ai_client),
    event_store: EventStore = Depends(get_event_store),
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
            fix_id=None,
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
            response_time_ms=0,
            token_count=None,
        )

    is_fake_ai = bool(getattr(ai_client, "is_fake", False)) or isinstance(
        ai_client, DeterministicFakeAIClient
    )
    model_name = (
        FAKE_AI_MODEL_NAME
        if is_fake_ai
        else ((request.model_name or "").strip() or get_default_model())
    )
    recorded_source = "test" if is_fake_ai else request.source
    masked_values, secret_map = mask_secrets(current_values)
    masked_yaml = dump_yaml(masked_values)
    failed_paths = get_failed_paths(errors_before)
    error_types = sorted({issue.error_type for issue in errors_before})

    ai_result: AIGenerationResult | None = None
    merged_masked: dict[str, Any] = masked_values
    errors_after: list[ValidationIssue] = errors_before
    retries = 0
    total_tokens = 0
    saw_token_count = False
    started_at = time.perf_counter()

    for attempt in range(2):
        retry_errors = errors_after if attempt > 0 else None
        prompt = _build_prompt(
            masked_yaml=masked_yaml,
            schema_content=request.schema_content,
            issues=errors_before,
            retry_errors=retry_errors,
        )

        try:
            ai_result = ai_client.generate_fix(prompt=prompt, model_name=model_name)
        except AIConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except AIResponseError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        if ai_result.token_count is not None:
            total_tokens += ai_result.token_count
            saw_token_count = True

        merged_masked = safe_merge(masked_values, ai_result.fix.patch, failed_paths=failed_paths)
        errors_after = validate_values(merged_masked, schema)

        if not errors_after:
            break
        if attempt == 0:
            retries = 1

    response_time_ms = int(round((time.perf_counter() - started_at) * 1000))
    token_count = total_tokens if saw_token_count else None
    passed_schema = len(errors_after) == 0 and ai_result is not None

    try:
        saved_event = event_store.record_fix(
            service_name=request.service_name,
            team_name=request.team_name,
            model_name=model_name,
            error_types=error_types,
            response_time_ms=response_time_ms,
            token_count=token_count,
            passed_schema=passed_schema,
            decision="pending",
            source=recorded_source,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not passed_schema or ai_result is None:
        raise HTTPException(
            status_code=422,
            detail={
                "fix_id": saved_event["fix_id"],
                "message": "AI patch failed schema validation after retry.",
                "errors_after": [issue.to_dict() for issue in errors_after],
            },
        )

    restored_values = unmask_secrets(merged_masked, secret_map)
    has_placeholder = len(find_placeholders(restored_values)) > 0

    return AnalyzeResponse(
        fix_id=saved_event["fix_id"],
        status="fixed",
        compliant=True,
        ai_called=True,
        retries=retries,
        model_name=model_name,
        source=recorded_source,
        patch=ai_result.fix.patch,
        fixed_yaml=dump_yaml(restored_values),
        reasoning=ai_result.fix.reasoning,
        errors_before=[issue.to_dict() for issue in errors_before],
        errors_after=[],
        secrets_masked=len(secret_map),
        response_time_ms=response_time_ms,
        token_count=token_count,
        has_placeholder=has_placeholder,
    )


@app.post("/api/validate", response_model=ValidateResponse)
def validate_yaml_endpoint(request: ValidateRequest) -> ValidateResponse:
    """Validate YAML syntax, JSON Schema compliance, and placeholder absence without calling AI."""
    try:
        result = validate_candidate_yaml(request.yaml_content, request.schema_content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ValidateResponse(**result)


@app.post("/api/events/{fix_id}/decision")
def record_decision(
    fix_id: str,
    request: DecisionRequest,
    event_store: EventStore = Depends(get_event_store),
) -> dict[str, Any]:
    """Atomically claim and record a decision (returns 409 if already decided)."""
    try:
        updated = event_store.update_decision(
            fix_id,
            decision=request.decision,
            review_time_seconds=request.review_time_seconds,
            reject_reason=request.reject_reason,
            pr_url=request.pr_url,
            pr_status=request.pr_status,
        )
    except DecisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if updated is None:
        raise HTTPException(status_code=404, detail=f"Fix event '{fix_id}' not found.")
    return updated


@app.post("/api/events/{fix_id}/decision/release")
def release_decision(
    fix_id: str,
    event_store: EventStore = Depends(get_event_store),
) -> dict[str, Any]:
    """Release a claimed decision back to pending if opening the PR failed."""
    try:
        released = event_store.release_decision(fix_id)
    except DecisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if released is None:
        raise HTTPException(status_code=404, detail=f"Fix event '{fix_id}' not found.")
    return released


@app.patch("/api/events/{fix_id}/pr")
def update_pr_status(
    fix_id: str,
    request: PRStatusUpdateRequest,
    event_store: EventStore = Depends(get_event_store),
) -> dict[str, Any]:
    """Update the PR status (open, merged, closed) for a recorded fix."""
    try:
        updated = event_store.update_pr_status(
            fix_id,
            pr_status=request.pr_status,
            pr_url=request.pr_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if updated is None:
        raise HTTPException(status_code=404, detail=f"Fix event '{fix_id}' not found.")
    return updated


@app.get("/api/events")
def list_events(
    source: str = Query(default="real"),
    team_name: str | None = Query(default=None),
    model_name: str | None = Query(default=None),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    event_store: EventStore = Depends(get_event_store),
) -> list[dict[str, Any]]:
    """List recorded usage events for one source ('real' or 'sample')."""
    try:
        return event_store.list_events(
            source=source,
            team_name=team_name,
            model_name=model_name,
            start_date=start_date,
            end_date=end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/metrics")
def get_metrics(
    source: str = Query(default="real"),
    team_name: str | None = Query(default=None),
    model_name: str | None = Query(default=None),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    event_store: EventStore = Depends(get_event_store),
) -> dict[str, Any]:
    """Return usage metrics computed from recorded events for one source."""
    try:
        events = event_store.list_events(
            source=source,
            team_name=team_name,
            model_name=model_name,
            start_date=start_date,
            end_date=end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    metrics = compute_metrics(events, manual_fix_time_seconds=get_manual_fix_time_seconds())
    metrics["source"] = source
    return metrics
