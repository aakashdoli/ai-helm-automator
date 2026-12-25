"""Streamlit UI for inspecting Helm services, reviewing AI fixes, and opening PRs."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

# Allow running both `streamlit run src/app.py` and `python -m ...`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests
import streamlit as st
import streamlit.components.v1 as components
from dotenv import load_dotenv

from src.ai_client import get_supported_models
from src.compliance import PLACEHOLDER_RELEASE_TAG, contains_placeholder
from src.events import REJECT_REASONS
from src.utils import (
    PRResult,
    create_github_pr,
    generate_html_diff,
    send_webhook_notification,
    sync_review_state,
)

load_dotenv()

TEAM_OPTIONS: tuple[str, ...] = (
    "platform",
    "payments",
    "checkout",
    "identity",
    "fulfillment",
    "data",
)

st.set_page_config(page_title="AI Helm Automator", layout="wide")


def get_api_base_url() -> str:
    return os.getenv("API_URL", "http://localhost:8000").rstrip("/")


def find_microservices(root_dir: Path | str | None = None) -> dict[str, Path]:
    """Scan the microservices directory for `values.yaml` files."""
    base = Path(root_dir) if root_dir is not None else PROJECT_ROOT / "microservices"
    if not base.exists():
        return {}

    services: dict[str, Path] = {}
    for values_file in sorted(base.glob("*/values.yaml")):
        services[values_file.parent.name] = values_file
    return services


def load_default_schema() -> tuple[str, str | None]:
    """Read the default corporate JSON Schema from data/schema.json."""
    schema_path = PROJECT_ROOT / "data" / "schema.json"
    try:
        return schema_path.read_text(encoding="utf-8"), None
    except OSError as exc:
        return "{}", f"Could not read schema file at {schema_path}: {exc}"


def compute_review_time_seconds(shown_at: float | None, now: float | None = None) -> float | None:
    """Calculate elapsed review time in seconds from when the fix was first shown."""
    if shown_at is None:
        return None
    current = time.monotonic() if now is None else now
    return max(0.0, round(current - shown_at, 2))


def determine_acceptance_decision(proposed_yaml: str, submitted_yaml: str) -> str:
    """Save 'accepted' when the YAML text was not changed, else 'edited_then_accepted'."""
    if submitted_yaml.strip() == proposed_yaml.strip():
        return "accepted"
    return "edited_then_accepted"


def select_display_yaml(
    fixed_yaml: str,
    decision_saved: dict[str, Any] | None,
    accepted_yaml: str | None,
) -> tuple[str, str]:
    """Choose whether to display the final accepted YAML or the original AI suggestion.

    Accepted YAML stays in session state only and is never written to SQLite.
    """
    if (
        decision_saved
        and decision_saved.get("decision") in ("accepted", "edited_then_accepted")
        and accepted_yaml
    ):
        return "Final version", accepted_yaml
    return "Proposed Changes (Diff)", fixed_yaml


def request_ai_analysis(
    yaml_content: str,
    schema_content: str,
    model_name: str,
    service_name: str = "unknown",
    team_name: str = "platform",
) -> tuple[dict[str, Any] | None, str | None]:
    """Call the FastAPI backend to validate and (if needed) generate a patch."""
    api_base_url = get_api_base_url()
    try:
        response = requests.post(
            f"{api_base_url}/api/analyze",
            json={
                "yaml_content": yaml_content,
                "schema_content": schema_content,
                "model_name": model_name,
                "service_name": service_name,
                "team_name": team_name,
            },
            timeout=60,
        )
    except requests.RequestException as exc:
        return None, f"API connection error ({api_base_url}): {exc}"

    if response.ok:
        return response.json(), None

    try:
        payload = response.json()
        detail = payload.get("detail", response.text)
    except ValueError:
        detail = response.text

    if isinstance(detail, dict):
        message = detail.get("message", "Analysis failed.")
        errors = detail.get("errors_after", [])
        if errors:
            lines = "\n".join(f"- {err.get('path')}: {err.get('message')}" for err in errors)
            return None, f"{message}\n{lines}"
        return None, message

    return None, f"API error ({response.status_code}): {detail}"


def validate_yaml_via_api(
    yaml_content: str,
    schema_content: str,
    api_base_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Check YAML syntax, JSON Schema, and placeholder absence on the backend (no AI call)."""
    base = (api_base_url or get_api_base_url()).rstrip("/")
    try:
        response = requests.post(
            f"{base}/api/validate",
            json={"yaml_content": yaml_content, "schema_content": schema_content},
            timeout=15,
        )
    except requests.RequestException as exc:
        return None, f"Could not validate YAML via API ({base}): {exc}"

    if response.ok:
        return response.json(), None

    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    return None, f"Validation request failed ({response.status_code}): {detail}"


def submit_decision(
    fix_id: str,
    *,
    decision: str,
    review_time_seconds: float | None,
    reject_reason: str | None = None,
    pr_url: str | None = None,
    pr_status: str | None = None,
    api_base_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, int | None]:
    """Claim and record a decision via the FastAPI backend.

    Returns `(saved_event, error_message, status_code)`.
    """
    base = (api_base_url or get_api_base_url()).rstrip("/")
    try:
        response = requests.post(
            f"{base}/api/events/{fix_id}/decision",
            json={
                "decision": decision,
                "review_time_seconds": review_time_seconds,
                "reject_reason": reject_reason,
                "pr_url": pr_url,
                "pr_status": pr_status,
            },
            timeout=15,
        )
    except requests.RequestException as exc:
        return None, f"Could not save decision to API ({base}): {exc}", None

    if response.ok:
        return response.json(), None, response.status_code

    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    return None, f"Failed to save decision ({response.status_code}): {detail}", response.status_code


def release_decision(
    fix_id: str,
    api_base_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Release a claimed decision back to pending if PR creation failed."""
    base = (api_base_url or get_api_base_url()).rstrip("/")
    try:
        response = requests.post(
            f"{base}/api/events/{fix_id}/decision/release",
            timeout=15,
        )
    except requests.RequestException as exc:
        return None, f"Could not release decision ({base}): {exc}"

    if response.ok:
        return response.json(), None

    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    return None, f"Failed to release decision ({response.status_code}): {detail}"


def attach_pr_to_event(
    fix_id: str,
    *,
    pr_url: str,
    pr_status: str = "open",
    api_base_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Attach the created PR URL and open status to an already-claimed event."""
    base = (api_base_url or get_api_base_url()).rstrip("/")
    try:
        response = requests.patch(
            f"{base}/api/events/{fix_id}/pr",
            json={"pr_url": pr_url, "pr_status": pr_status},
            timeout=15,
        )
    except requests.RequestException as exc:
        return None, f"Could not attach PR URL to event ({base}): {exc}"

    if response.ok:
        return response.json(), None

    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    return None, f"Failed to attach PR URL ({response.status_code}): {detail}"


def format_validation_errors(errors: list[dict[str, Any]]) -> str:
    lines = [f"- `{err.get('path', '<root>')}`: {err.get('message', 'Invalid value')}" for err in errors]
    return "Cannot open PR — YAML failed validation:\n" + "\n".join(lines)


def execute_accept_flow(
    *,
    fix_id: str | None,
    service_name: str,
    proposed_yaml: str,
    yaml_to_commit: str,
    schema_content: str,
    reasoning: str,
    review_time_seconds: float | None,
    github_configured: bool,
    pr_creator: Any = create_github_pr,
    api_base_url: str | None = None,
) -> tuple[bool, str, dict[str, Any] | None, PRResult | None]:
    """Validate candidate YAML, claim decision before opening PR, and release if PR fails."""
    # 1. Always validate on the backend (syntax, schema, and placeholder) without calling AI.
    validation, val_err = validate_yaml_via_api(
        yaml_to_commit, schema_content, api_base_url=api_base_url
    )
    if val_err or validation is None:
        return False, val_err or "Validation failed.", None, None

    if not validation.get("valid", False):
        return False, format_validation_errors(validation.get("errors", [])), None, None

    # 2. Save 'accepted' if text was unchanged, otherwise 'edited_then_accepted'.
    decision = determine_acceptance_decision(proposed_yaml, yaml_to_commit)

    # 3. Claim the decision BEFORE opening a PR so double clicks cannot open two PRs.
    saved_event: dict[str, Any] | None = None
    if fix_id:
        saved_event, claim_err, status_code = submit_decision(
            fix_id,
            decision=decision,
            review_time_seconds=review_time_seconds,
            api_base_url=api_base_url,
        )
        if claim_err:
            if status_code == 409:
                return False, "This fix already has a recorded decision.", None, None
            return False, claim_err, None, None

    # 4. Open PR (when configured). If it fails, release the claim so the user can retry.
    pr_result: PRResult | None = None
    if github_configured:
        rel_path = f"microservices/{service_name}/values.yaml"
        pr_result = pr_creator(
            service_name=service_name,
            file_path=rel_path,
            yaml_content=yaml_to_commit,
            reasoning=reasoning,
        )
        if not pr_result.success or not pr_result.pr_url:
            if fix_id:
                release_decision(fix_id, api_base_url=api_base_url)
            return False, pr_result.error or "Failed to create Pull Request.", None, pr_result

        if fix_id:
            updated, attach_err = attach_pr_to_event(
                fix_id,
                pr_url=pr_result.pr_url,
                pr_status="open",
                api_base_url=api_base_url,
            )
            if updated is not None:
                saved_event = updated
            elif attach_err:
                return (
                    True,
                    f"PR created ({pr_result.pr_url}), but failed to link PR in DB: {attach_err}",
                    saved_event,
                    pr_result,
                )

    if pr_result and pr_result.success and pr_result.pr_url:
        return (
            True,
            f"Decision recorded (`{decision}`) and PR created on branch `{pr_result.branch_name}`.",
            saved_event,
            pr_result,
        )

    return True, f"Decision recorded (`{decision}`).", saved_event, None


def _handle_accept_click(
    *,
    fix_id: str | None,
    service_name: str,
    proposed_yaml: str,
    yaml_to_commit: str,
    schema_content: str,
    reasoning: str,
    review_time_seconds: float | None,
) -> None:
    github_configured = bool(
        os.getenv("GITHUB_TOKEN", "").strip() and os.getenv("GITHUB_REPO", "").strip()
    )

    with st.spinner("Validating YAML and recording decision..."):
        ok, message, saved_event, pr_result = execute_accept_flow(
            fix_id=fix_id,
            service_name=service_name,
            proposed_yaml=proposed_yaml,
            yaml_to_commit=yaml_to_commit,
            schema_content=schema_content,
            reasoning=reasoning,
            review_time_seconds=review_time_seconds,
            github_configured=github_configured,
        )

    if not ok:
        st.error(message)
        return

    st.session_state["decision_saved"] = saved_event or {
        "fix_id": fix_id or "local",
        "decision": determine_acceptance_decision(proposed_yaml, yaml_to_commit),
        "pr_url": pr_result.pr_url if pr_result else None,
    }
    st.session_state["accepted_yaml"] = yaml_to_commit
    st.session_state["pr_result"] = pr_result
    st.session_state["edit_mode"] = False
    st.session_state["reject_mode"] = False

    if pr_result and pr_result.success and pr_result.pr_url:
        send_webhook_notification(service_name, pr_result.pr_url, reasoning)

    st.rerun()


def main() -> None:
    st.title("AI Helm Automator")

    with st.sidebar:
        st.header("Settings")
        model_choice = st.selectbox("AI Model", get_supported_models())
        team_name = st.selectbox("Team", list(TEAM_OPTIONS))

        services = find_microservices()
        service_names = list(services.keys()) if services else ["No Services Found"]
        selected_service = st.selectbox("Select Microservice", service_names)

    default_schema, schema_err = load_default_schema()
    if schema_err:
        st.warning(schema_err)

    if not services or selected_service == "No Services Found":
        st.info("No microservices found under `microservices/*/values.yaml`.")
        return

    file_path = services[selected_service]
    try:
        default_yaml = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        st.error(f"Could not read `{file_path}`: {exc}")
        return

    col1, col2 = st.columns(2)
    with col1:
        st.subheader(f"Service: {selected_service}")
        yaml_input = st.text_area(
            "Current values.yaml",
            default_yaml,
            height=280,
            key=f"yaml_input_{selected_service}",
        )
    with col2:
        st.subheader("Compliance Policy")
        schema_input = st.text_area(
            "JSON Schema",
            default_schema,
            height=280,
            key="schema_input",
        )

    # Clear any cached AI fix and timers whenever the service, YAML, or schema changes.
    sync_review_state(st.session_state, selected_service, yaml_input, schema_input)

    if st.button(f"Analyze with {model_choice}"):
        with st.spinner(f"Validating and analyzing with {model_choice}..."):
            result, error = request_ai_analysis(
                yaml_content=yaml_input,
                schema_content=schema_input,
                model_name=model_choice,
                service_name=selected_service,
                team_name=team_name,
            )

        if error:
            st.error(error)
        elif result:
            st.session_state["ai_response"] = result
            st.session_state["fixed_yaml"] = result.get("fixed_yaml")
            st.session_state["accepted_yaml"] = None
            st.session_state["pr_result"] = None
            st.session_state["fix_shown_at"] = time.monotonic()
            st.session_state["edit_mode"] = False
            st.session_state["reject_mode"] = False
            st.session_state["decision_saved"] = None

    ai_response = st.session_state.get("ai_response")
    fixed_yaml = st.session_state.get("fixed_yaml")

    if not ai_response:
        return

    if ai_response.get("status") == "already_compliant":
        st.success(ai_response.get("reasoning", "Configuration is already compliant."))
        return

    if not fixed_yaml:
        return

    fix_id = ai_response.get("fix_id")
    reasoning = ai_response.get("reasoning", "")
    decision_saved = st.session_state.get("decision_saved")
    accepted_yaml = st.session_state.get("accepted_yaml")
    section_title, display_yaml = select_display_yaml(fixed_yaml, decision_saved, accepted_yaml)

    # Once an accepted or edited fix is locked, show the final accepted YAML (not the raw AI suggestion).
    if decision_saved:
        if section_title == "Final version":
            st.subheader("Final version")
            st.code(display_yaml, language="yaml")
        else:
            st.info(f"**Reasoning:** {reasoning}")
            st.subheader("Proposed Changes (Diff)")
            components.html(generate_html_diff(yaml_input, fixed_yaml), height=320, scrolling=True)

        saved_choice = decision_saved.get("decision", "decided")
        saved_id = str(decision_saved.get("fix_id", ""))[:8]
        st.success(f"Decision locked: `{saved_choice}` (fix `{saved_id}`).")
        saved_pr_url = decision_saved.get("pr_url")
        pr_result = st.session_state.get("pr_result")
        pr_url = saved_pr_url or (pr_result.pr_url if pr_result else None)
        if pr_url:
            st.link_button("View PR", pr_url)
        elif saved_choice in ("accepted", "edited_then_accepted"):
            st.caption("GitHub PR skipped because GITHUB_TOKEN and GITHUB_REPO are not configured.")
        return

    st.info(f"**Reasoning:** {reasoning}")
    if ai_response.get("secrets_masked", 0) > 0:
        st.caption(
            f"Protected {ai_response['secrets_masked']} sensitive value(s) "
            "before calling the AI and restored them in the output."
        )

    errors_before = ai_response.get("errors_before", [])
    if errors_before:
        with st.expander(f"Schema issues found ({len(errors_before)})", expanded=False):
            for issue in errors_before:
                st.markdown(
                    f"- `{issue['error_type']}` at `{issue['path']}`: {issue['message']}"
                )

    st.subheader("Proposed Changes (Diff)")
    diff_html = generate_html_diff(yaml_input, fixed_yaml)
    components.html(diff_html, height=320, scrolling=True)

    has_placeholder = bool(ai_response.get("has_placeholder")) or contains_placeholder(fixed_yaml)
    if has_placeholder:
        st.warning(
            f"This fix contains `{PLACEHOLDER_RELEASE_TAG}`. "
            "Click **Edit** and replace it with a real container image tag before opening a PR."
        )

    btn_accept, btn_edit, btn_reject = st.columns(3)
    with btn_accept:
        if st.button(
            f"Accept & Open PR ({selected_service})",
            type="primary",
            disabled=has_placeholder,
        ):
            review_secs = compute_review_time_seconds(st.session_state.get("fix_shown_at"))
            _handle_accept_click(
                fix_id=fix_id,
                service_name=selected_service,
                proposed_yaml=fixed_yaml,
                yaml_to_commit=fixed_yaml,
                schema_content=schema_input,
                reasoning=reasoning,
                review_time_seconds=review_secs,
            )

    with btn_edit:
        if st.button("Edit"):
            st.session_state["edit_mode"] = not st.session_state.get("edit_mode", False)
            st.session_state["reject_mode"] = False

    with btn_reject:
        if st.button("Reject"):
            st.session_state["reject_mode"] = not st.session_state.get("reject_mode", False)
            st.session_state["edit_mode"] = False

    # Edit panel: adjust proposed YAML, validate via backend, then claim + open PR.
    if st.session_state.get("edit_mode"):
        st.subheader("Edit Proposed YAML")
        edited_yaml = st.text_area(
            "Edited values.yaml",
            value=fixed_yaml,
            height=280,
            key=f"edited_yaml_{fix_id or selected_service}",
        )
        if edited_yaml != fixed_yaml:
            st.caption("Updated Diff (after your edits)")
            components.html(generate_html_diff(yaml_input, edited_yaml), height=260, scrolling=True)

        if st.button("Accept Edited Fix & Open PR", type="primary"):
            review_secs = compute_review_time_seconds(st.session_state.get("fix_shown_at"))
            _handle_accept_click(
                fix_id=fix_id,
                service_name=selected_service,
                proposed_yaml=fixed_yaml,
                yaml_to_commit=edited_yaml,
                schema_content=schema_input,
                reasoning=reasoning,
                review_time_seconds=review_secs,
            )

    # Reject panel: pick a structured reason and record rejection (no PR opened).
    if st.session_state.get("reject_mode"):
        st.subheader("Reject Fix")
        reason = st.selectbox("Reject reason", list(REJECT_REASONS))
        if st.button("Confirm Reject"):
            review_secs = compute_review_time_seconds(st.session_state.get("fix_shown_at"))
            if fix_id:
                saved, err, status_code = submit_decision(
                    fix_id,
                    decision="rejected",
                    review_time_seconds=review_secs,
                    reject_reason=reason,
                )
                if err:
                    if status_code == 409:
                        st.error("This fix already has a recorded decision.")
                    else:
                        st.error(err)
                else:
                    st.session_state["decision_saved"] = saved
                    st.session_state["reject_mode"] = False
                    st.rerun()
            else:
                st.session_state["decision_saved"] = {
                    "fix_id": "local",
                    "decision": "rejected",
                }
                st.session_state["reject_mode"] = False
                st.rerun()


if __name__ == "__main__":
    main()
