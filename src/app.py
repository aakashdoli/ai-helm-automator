"""Streamlit UI for inspecting Helm services, reviewing AI fixes, and opening PRs."""

from __future__ import annotations

import os
import sys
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
from src.utils import (
    create_github_pr,
    generate_html_diff,
    send_webhook_notification,
    sync_review_state,
)

load_dotenv()

st.set_page_config(page_title="AI Helm Automator", layout="wide")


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


def request_ai_analysis(
    yaml_content: str,
    schema_content: str,
    model_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Call the FastAPI backend to validate and (if needed) generate a patch."""
    api_base_url = os.getenv("API_URL", "http://localhost:8000").rstrip("/")
    try:
        response = requests.post(
            f"{api_base_url}/api/analyze",
            json={
                "yaml_content": yaml_content,
                "schema_content": schema_content,
                "model_name": model_name,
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


def main() -> None:
    st.title("AI Helm Automator")

    with st.sidebar:
        st.header("Settings")
        model_choice = st.selectbox("AI Model", get_supported_models())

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

    # Clear any cached AI fix whenever the service, YAML, or schema changes.
    sync_review_state(st.session_state, selected_service, yaml_input, schema_input)

    if st.button(f"Analyze with {model_choice}"):
        with st.spinner(f"Validating and analyzing with {model_choice}..."):
            result, error = request_ai_analysis(yaml_input, schema_input, model_choice)

        if error:
            st.error(error)
        elif result:
            st.session_state["ai_response"] = result
            st.session_state["fixed_yaml"] = result.get("fixed_yaml")
            st.session_state["pr_result"] = None

    ai_response = st.session_state.get("ai_response")
    fixed_yaml = st.session_state.get("fixed_yaml")

    if not ai_response:
        return

    if ai_response.get("status") == "already_compliant":
        st.success(ai_response.get("reasoning", "Configuration is already compliant."))
        return

    if fixed_yaml:
        st.info(f"**Reasoning:** {ai_response.get('reasoning', '')}")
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

        if st.button(f"Open PR for {selected_service}"):
            with st.spinner("Creating branch and opening Pull Request..."):
                rel_path = f"microservices/{selected_service}/values.yaml"
                pr_result = create_github_pr(
                    service_name=selected_service,
                    file_path=rel_path,
                    yaml_content=fixed_yaml,
                    reasoning=ai_response.get("reasoning", ""),
                )
                st.session_state["pr_result"] = pr_result

            if pr_result.success and pr_result.pr_url:
                st.success(f"PR created on branch `{pr_result.branch_name}`.")
                st.link_button("View PR", pr_result.pr_url)
                sent, msg = send_webhook_notification(
                    selected_service,
                    pr_result.pr_url,
                    ai_response.get("reasoning", ""),
                )
                if not sent:
                    st.warning(msg)
            else:
                st.error(pr_result.error or "Failed to create Pull Request.")


if __name__ == "__main__":
    main()
