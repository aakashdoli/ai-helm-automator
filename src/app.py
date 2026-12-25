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


def submit_decision(
    fix_id: str,
    *,
    decision: str,
    review_time_seconds: float | None,
    reject_reason: str | None = None,
    pr_url: str | None = None,
    pr_status: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Send the developer's Accept / Edit / Reject decision to the FastAPI backend."""
    api_base_url = get_api_base_url()
    try:
        response = requests.post(
            f"{api_base_url}/api/events/{fix_id}/decision",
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
        return None, f"Could not save decision to API ({api_base_url}): {exc}"

    if response.ok:
        return response.json(), None

    try:
        detail = response.json().get("detail", response.text)
    except ValueError:
        detail = response.text
    return None, f"Failed to save decision ({response.status_code}): {detail}"


def _open_pr_and_record_acceptance(
    *,
    fix_id: str | None,
    service_name: str,
    yaml_to_commit: str,
    reasoning: str,
    decision: str,
    review_time_seconds: float | None,
) -> None:
    """Open a GitHub PR (when configured) and record the accepted decision via the backend."""
    github_configured = bool(
        os.getenv("GITHUB_TOKEN", "").strip() and os.getenv("GITHUB_REPO", "").strip()
    )

    pr_result: PRResult | None = None
    pr_url: str | None = None
    pr_status: str | None = None

    if github_configured:
        with st.spinner("Creating branch and opening Pull Request..."):
            rel_path = f"microservices/{service_name}/values.yaml"
            pr_result = create_github_pr(
                service_name=service_name,
                file_path=rel_path,
                yaml_content=yaml_to_commit,
                reasoning=reasoning,
            )
            st.session_state["pr_result"] = pr_result

        if not pr_result.success:
            st.error(pr_result.error or "Failed to create Pull Request.")
            return

        pr_url = pr_result.pr_url
        pr_status = "open"

    if fix_id:
        saved, err = submit_decision(
            fix_id,
            decision=decision,
            review_time_seconds=review_time_seconds,
            pr_url=pr_url,
            pr_status=pr_status,
        )
        if err:
            st.error(err)
            return
        st.session_state["decision_saved"] = saved

    st.session_state["edit_mode"] = False
    st.session_state["reject_mode"] = False

    if pr_result and pr_result.success and pr_result.pr_url:
        st.success(
            f"Decision recorded (`{decision}`) and PR created on branch `{pr_result.branch_name}`."
        )
        st.link_button("View PR", pr_result.pr_url)
        sent, msg = send_webhook_notification(service_name, pr_result.pr_url, reasoning)
        if not sent:
            st.warning(msg)
    else:
        st.success(f"Decision recorded (`{decision}`).")
        st.warning(
            "GitHub PR skipped because GITHUB_TOKEN and GITHUB_REPO are not configured."
        )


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

    # Review decision buttons: Accept, Edit, Reject.
    decision_saved = st.session_state.get("decision_saved")
    if decision_saved:
        st.caption(
            f"Recorded decision: `{decision_saved['decision']}` "
            f"(fix `{decision_saved['fix_id'][:8]}`)"
        )

    btn_accept, btn_edit, btn_reject = st.columns(3)
    with btn_accept:
        if st.button(f"Accept & Open PR ({selected_service})", type="primary"):
            review_secs = compute_review_time_seconds(st.session_state.get("fix_shown_at"))
            _open_pr_and_record_acceptance(
                fix_id=fix_id,
                service_name=selected_service,
                yaml_to_commit=fixed_yaml,
                reasoning=reasoning,
                decision="accepted",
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

    # Edit panel: adjust proposed YAML, preview updated diff, then accept + open PR.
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
            _open_pr_and_record_acceptance(
                fix_id=fix_id,
                service_name=selected_service,
                yaml_to_commit=edited_yaml,
                reasoning=reasoning,
                decision="edited_then_accepted",
                review_time_seconds=review_secs,
            )

    # Reject panel: pick a structured reason and record rejection (no PR opened).
    if st.session_state.get("reject_mode"):
        st.subheader("Reject Fix")
        reason = st.selectbox("Reject reason", list(REJECT_REASONS))
        if st.button("Confirm Reject"):
            review_secs = compute_review_time_seconds(st.session_state.get("fix_shown_at"))
            if fix_id:
                saved, err = submit_decision(
                    fix_id,
                    decision="rejected",
                    review_time_seconds=review_secs,
                    reject_reason=reason,
                )
                if err:
                    st.error(err)
                else:
                    st.session_state["decision_saved"] = saved
                    st.session_state["reject_mode"] = False
                    st.warning(f"Fix rejected (`{reason}`). No PR was opened.")
            else:
                st.warning(f"Fix rejected (`{reason}`). No PR was opened.")


if __name__ == "__main__":
    main()
