"""Capture real Playwright screenshots of AI Helm Automator for the README walkthrough.

Playwright is only needed to run this script and is intentionally NOT listed in
requirements.txt. Install it locally in your virtual environment first:

    pip install playwright
    playwright install chromium

Usage:
    python scripts/take_screenshots.py

This script:
- Uses real Gemini (USE_FAKE_AI=false) with your GEMINI_API_KEY from .env
- Uses an isolated temporary SQLite database (never touches state/events.db or Docker volumes)
- Forces GITHUB_TOKEN, GITHUB_REPO, and WEBHOOK_URL to empty strings without modifying .env
- Captures all 8 screenshots at 1440x900 in Streamlit light theme into docs/screenshots/
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import dotenv_values
from playwright.sync_api import Locator, Page, sync_playwright

from scripts.seed_sample import seed_sample_events
from src.compliance import PLACEHOLDER_RELEASE_TAG

SCREENSHOTS_DIR = PROJECT_ROOT / "docs" / "screenshots"
BACKEND_PORT = 8011
FRONTEND_PORT = 8511
BACKEND_URL = f"http://127.0.0.1:{BACKEND_PORT}"
FRONTEND_URL = f"http://127.0.0.1:{FRONTEND_PORT}"
VIEWPORT = {"width": 1440, "height": 900}


def wait_for_http_ok(url: str, timeout_seconds: float = 45.0) -> None:
    """Poll a local health URL until it returns HTTP 200."""
    deadline = time.monotonic() + timeout_seconds
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:
            last_err = exc
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for {url} (last error: {last_err})")


def wait_for_streamlit_idle(page: Page, timeout_ms: int = 60_000, settle_ms: int = 700) -> None:
    """Wait until Streamlit finishes running and all spinners disappear."""
    page.wait_for_selector('[data-testid="stAppViewContainer"]', timeout=timeout_ms)
    # Wait briefly for a triggered rerun to start before checking idle.
    page.wait_for_timeout(350)
    page.locator('[data-testid="stStatusWidget"]').wait_for(state="hidden", timeout=timeout_ms)
    page.locator('[data-testid="stSpinner"]').wait_for(state="hidden", timeout=timeout_ms)
    page.wait_for_timeout(settle_ms)


def select_sidebar_option(page: Page, label: str, option_text: str) -> None:
    """Select an option from a Streamlit sidebar selectbox by its label."""
    sidebar = page.locator('[data-testid="stSidebar"]')
    combo = sidebar.get_by_role("combobox", name=label)
    combo.click()
    page.get_by_role("option", name=option_text, exact=True).click()
    wait_for_streamlit_idle(page)


def scroll_main_to(page: Page, top: int) -> None:
    """Scroll Streamlit's main container to an exact vertical offset."""
    page.evaluate(
        """(y) => {
            const el = document.querySelector('[data-testid="stMain"]')
                || document.querySelector('section.main')
                || document.documentElement;
            el.scrollTo({ top: y, behavior: 'instant' });
        }""",
        top,
    )
    page.wait_for_timeout(300)


def scroll_locator_to_top(page: Page, locator: Locator, offset: int = -24) -> None:
    """Scroll Streamlit's main container so a target element sits cleanly near the top."""
    locator.first.evaluate(
        """(target, off) => {
            const main = document.querySelector('[data-testid="stMain"]')
                || document.querySelector('section.main');
            if (!target || !main) return;
            const targetRect = target.getBoundingClientRect();
            const mainRect = main.getBoundingClientRect();
            main.scrollTo({
                top: main.scrollTop + (targetRect.top - mainRect.top) + off,
                behavior: 'instant',
            });
        }""",
        offset,
    )
    page.wait_for_timeout(350)


def build_isolated_env(temp_db_path: Path) -> dict[str, str]:
    """Build subprocess env with real Gemini key, temp DB, and GitHub/Slack disabled."""
    dotenv_map = dotenv_values(PROJECT_ROOT / ".env")
    gemini_key = os.getenv("GEMINI_API_KEY") or dotenv_map.get("GEMINI_API_KEY") or ""
    if not gemini_key.strip():
        raise RuntimeError(
            "GEMINI_API_KEY is required for real screenshots (set in .env or environment)."
        )

    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": str(PROJECT_ROOT),
            "GEMINI_API_KEY": gemini_key.strip(),
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "USE_FAKE_AI": "false",
            "EVENTS_DB_PATH": str(temp_db_path),
            "API_URL": BACKEND_URL,
            "GITHUB_TOKEN": "",
            "GITHUB_REPO": "",
            "WEBHOOK_URL": "",
            "MANUAL_FIX_TIME_SECONDS": "",
        }
    )
    return env


def save_shot(page: Page, filename: str) -> Path:
    """Capture a viewport screenshot and verify file size."""
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = SCREENSHOTS_DIR / filename
    page.screenshot(path=str(out_path), full_page=False)
    size_kb = out_path.stat().st_size / 1024
    print(f"Saved {out_path.relative_to(PROJECT_ROOT)} ({size_kb:.1f} KB)")
    return out_path


def capture_all_screenshots() -> list[Path]:
    """Start backend + frontend on isolated ports/temp DB and capture all 8 walkthrough shots."""
    saved_paths: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="ai_helm_screenshots_") as tmp_dir:
        temp_db = Path(tmp_dir) / "screenshots_events.db"
        # Seed ONLY synthetic SAMPLE DATA into the temporary DB for screenshot 8.
        seed_sample_events(db_path=temp_db, reset=True)

        env = build_isolated_env(temp_db)
        python_exe = sys.executable

        backend_proc = subprocess.Popen(
            [
                python_exe,
                "-m",
                "uvicorn",
                "src.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(BACKEND_PORT),
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        frontend_proc = subprocess.Popen(
            [
                python_exe,
                "-m",
                "streamlit",
                "run",
                "src/app.py",
                "--server.port",
                str(FRONTEND_PORT),
                "--server.address",
                "127.0.0.1",
                "--server.headless",
                "true",
                "--theme.base",
                "light",
                "--browser.gatherUsageStats",
                "false",
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        try:
            wait_for_http_ok(f"{BACKEND_URL}/healthz")
            wait_for_http_ok(f"{FRONTEND_URL}/_stcore/health")

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    viewport=VIEWPORT,
                    color_scheme="light",
                    device_scale_factor=1,
                )
                page = context.new_page()

                # 1. Choose service: payment-service selected with settings visible.
                page.goto(FRONTEND_URL, wait_until="networkidle")
                wait_for_streamlit_idle(page)
                select_sidebar_option(page, "Select Microservice", "payment-service")
                page.get_by_role("heading", name="AI Helm Automator").click()
                scroll_main_to(page, 0)
                saved_paths.append(save_shot(page, "01-choose-service.png"))

                # Trigger live Gemini analysis on payment-service and wait for result.
                page.get_by_role("button", name="Analyze with gemini-3.5-flash-lite").click()
                page.get_by_text("Proposed Changes (Diff)").wait_for(
                    state="visible", timeout=90_000
                )
                wait_for_streamlit_idle(page, timeout_ms=30_000, settle_ms=1000)

                # Guard: fail loudly if real Gemini did NOT emit the placeholder.
                if page.get_by_text(PLACEHOLDER_RELEASE_TAG).count() == 0:
                    raise RuntimeError(
                        "Real Gemini did not return REPLACE_WITH_RELEASE_TAG for payment-service. "
                        "Stopping instead of faking screenshot 04-accept-blocked.png."
                    )

                # 2. Problems found: open the Schema issues expander.
                expander = page.locator('[data-testid="stExpander"]').first
                expander.locator("summary").click()
                expander.get_by_text("image_tag").wait_for(state="visible", timeout=10_000)
                wait_for_streamlit_idle(page, settle_ms=500)
                scroll_locator_to_top(page, page.locator('[data-testid="stAlert"]'), offset=-76)
                saved_paths.append(save_shot(page, "02-problems-found.png"))

                # 3. AI fix: collapse expander so Analyze button, Reasoning, and Diff are framed.
                expander.locator("summary").click()
                wait_for_streamlit_idle(page, settle_ms=600)
                scroll_locator_to_top(
                    page,
                    page.get_by_role("button", name="Analyze with gemini-3.5-flash-lite"),
                    offset=-90,
                )
                saved_paths.append(save_shot(page, "03-ai-fix.png"))

                # 4. Accept blocked: scroll down so warning banner + disabled Accept button stand out.
                accept_btn = page.get_by_role("button", name="Accept & Open PR (payment-service)")
                if not accept_btn.is_disabled():
                    raise RuntimeError(
                        "Expected Accept button to be disabled while placeholder is present."
                    )
                scroll_locator_to_top(
                    page, page.get_by_role("heading", name="Proposed Changes (Diff)"), offset=-76
                )
                saved_paths.append(save_shot(page, "04-accept-blocked.png"))

                # 5. Edit fix: click Edit, replace placeholder with 1.2.0, show updated diff.
                page.get_by_role("button", name="Edit", exact=True).click()
                page.get_by_role("heading", name="Edit Proposed YAML").wait_for(
                    state="visible", timeout=15_000
                )
                wait_for_streamlit_idle(page, settle_ms=400)
                edit_box = page.get_by_label("Edited values.yaml")
                current_text = edit_box.input_value()
                if PLACEHOLDER_RELEASE_TAG not in current_text:
                    raise RuntimeError("Placeholder missing from Edit text area.")
                updated_text = current_text.replace(PLACEHOLDER_RELEASE_TAG, "1.2.0")
                edit_box.fill(updated_text)
                edit_box.press("ControlOrMeta+Enter")
                page.get_by_text("Updated Diff (after your edits)").wait_for(
                    state="visible", timeout=15_000
                )
                wait_for_streamlit_idle(page, settle_ms=800)
                # Scroll the textarea back to top so `tag: 1.2.0` is visible and remove focus outline.
                edit_box.evaluate("el => { el.scrollTop = 0; el.blur(); }")
                scroll_locator_to_top(
                    page, page.get_by_role("heading", name="Edit Proposed YAML"), offset=-76
                )
                saved_paths.append(save_shot(page, "05-edit-fix.png"))

                # 6. Decision saved: click Accept Edited Fix & Open PR; confirm Final version & buttons gone.
                page.get_by_role("button", name="Accept Edited Fix & Open PR").click()
                page.get_by_role("heading", name="Final version").wait_for(
                    state="visible", timeout=20_000
                )
                page.get_by_text("Decision locked:").wait_for(state="visible", timeout=20_000)
                wait_for_streamlit_idle(page, settle_ms=800)
                if page.get_by_role("button", name="Reject").count() != 0:
                    raise RuntimeError("Decision buttons should be hidden after saving decision.")
                if page.get_by_text(PLACEHOLDER_RELEASE_TAG).count() != 0:
                    raise RuntimeError(
                        "Placeholder should not appear in the Final version view after accepting."
                    )
                scroll_locator_to_top(
                    page, page.get_by_role("heading", name="Final version"), offset=-76
                )
                saved_paths.append(save_shot(page, "06-decision-saved.png"))

                # 7. Already correct: switch to billing-service, click Analyze -> AI not called.
                select_sidebar_option(page, "Select Microservice", "billing-service")
                page.get_by_role("heading", name="AI Helm Automator").click()
                page.get_by_role("button", name="Analyze with gemini-3.5-flash-lite").click()
                page.get_by_text("already complies with the schema").wait_for(
                    state="visible", timeout=20_000
                )
                wait_for_streamlit_idle(page, settle_ms=600)
                scroll_main_to(page, 0)
                saved_paths.append(save_shot(page, "07-already-correct.png"))

                # 8. AI Value dashboard with SAMPLE DATA enabled and banner visible.
                page.locator('[data-testid="stSidebarNav"]').get_by_text("AI Value").click()
                page.get_by_role("heading", name="AI Value Dashboard").wait_for(
                    state="visible", timeout=20_000
                )
                wait_for_streamlit_idle(page, settle_ms=600)
                page.locator('[data-testid="stSidebar"]').get_by_text("Show SAMPLE DATA").click()
                page.get_by_text("Viewing synthetic sample data").wait_for(
                    state="visible", timeout=20_000
                )
                page.get_by_text("Fixes per Week (SAMPLE DATA)").wait_for(
                    state="visible", timeout=20_000
                )
                wait_for_streamlit_idle(page, settle_ms=1500)
                scroll_main_to(page, 0)
                saved_paths.append(save_shot(page, "08-ai-value-sample.png"))

                browser.close()
        finally:
            for proc in (frontend_proc, backend_proc):
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    return saved_paths


def main() -> int:
    capture_all_screenshots()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
