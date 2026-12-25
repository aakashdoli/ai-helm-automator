"""Weekly Slack summary reporter driven by the FastAPI backend metrics endpoint."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def fetch_weekly_metrics(
    api_base_url: str,
    *,
    days: int = 7,
    source: str = "real",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch metrics for the trailing `days` window from the backend API."""
    current = now or datetime.now(timezone.utc)
    start_date = (current - timedelta(days=days)).date().isoformat()
    end_date = current.date().isoformat()

    url = f"{api_base_url.rstrip('/')}/api/metrics"
    response = requests.get(
        url,
        params={"source": source, "start_date": start_date, "end_date": end_date},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


def _fix_word(count: int) -> str:
    return "fix" if count == 1 else "fixes"


def format_weekly_message(metrics: dict[str, Any]) -> str:
    """Format a concise, honest weekly summary message.

    Never emits misleading percentages when there are zero proposed or zero decided fixes.
    """
    source = metrics.get("source")
    if source == "sample":
        prefix = "[SAMPLE DATA] "
    elif source == "test":
        prefix = "[TEST DATA] "
    else:
        prefix = ""

    proposed = int(metrics.get("proposed", 0))
    if proposed == 0:
        return f"{prefix}No fixes this week."

    decided = int(metrics.get("decided", 0))
    pending = int(metrics.get("pending", 0))
    accepted = int(metrics.get("accepted_total", 0))
    rate_pct = metrics.get("acceptance_rate_pct")
    error_stats: list[dict[str, Any]] = list(metrics.get("error_type_stats", []))

    top_error = error_stats[0]["error_type"] if error_stats else "none"
    fix_label = _fix_word(proposed)

    if decided == 0 or rate_pct is None:
        return (
            f"{prefix}This week: {proposed} {fix_label} proposed, 0 decided yet "
            f"({pending} pending). Most common issue: {top_error}."
        )

    decided_errors = [item for item in error_stats if item.get("decided", 0) > 0]
    if decided_errors:
        weakest = min(
            decided_errors,
            key=lambda item: (
                item["acceptance_rate"] if item["acceptance_rate"] is not None else 1.0,
                -item["decided"],
                item["error_type"],
            ),
        )
        weak_error = (
            f"{weakest['error_type']} "
            f"({weakest['acceptance_rate_pct']}% of {weakest['decided']})"
        )
    else:
        weak_error = "none"

    return (
        f"{prefix}This week: {proposed} {fix_label} proposed, {accepted} of {decided} decided "
        f"were accepted ({rate_pct}%). Most common issue: {top_error}. "
        f"Lowest acceptance: {weak_error}."
    )


def send_slack_message(webhook_url: str, message: str) -> None:
    """Post the weekly summary to a Slack/Discord incoming webhook."""
    response = requests.post(
        webhook_url,
        json={"text": message, "content": message},
        timeout=10,
    )
    response.raise_for_status()


def run_weekly_report(
    *,
    api_base_url: str,
    webhook_url: str,
    dry_run: bool = False,
    days: int = 7,
    source: str = "real",
) -> int:
    """Fetch weekly metrics, format summary, and either print (--dry-run) or post to Slack."""
    try:
        metrics = fetch_weekly_metrics(api_base_url, days=days, source=source)
    except requests.RequestException as exc:
        logger.error("Failed to fetch weekly metrics from %s: %s", api_base_url, exc)
        return 1

    message = format_weekly_message(metrics)

    if dry_run:
        print(message)
        return 0

    if not webhook_url.strip():
        logger.error("WEBHOOK_URL is not configured; cannot send weekly Slack summary.")
        return 1

    try:
        send_slack_message(webhook_url.strip(), message)
    except requests.RequestException as exc:
        logger.error("Failed to send weekly Slack summary: %s", exc)
        return 1

    logger.info("Sent weekly Slack summary: %s", message)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Send a weekly AI Helm Automator summary to Slack."
    )
    parser.add_argument(
        "--api-url",
        default=os.getenv("API_URL", "http://localhost:8000"),
        help="Backend API base URL (default: API_URL env var or http://localhost:8000).",
    )
    parser.add_argument(
        "--webhook-url",
        default=os.getenv("WEBHOOK_URL", ""),
        help="Slack incoming webhook URL (default: WEBHOOK_URL env var).",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Number of days to include in the report (default: 7).",
    )
    parser.add_argument(
        "--source",
        choices=("real", "sample", "test"),
        default="real",
        help="Data source to report on (default: real).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the formatted message instead of posting to Slack.",
    )
    args = parser.parse_args(argv)

    return run_weekly_report(
        api_base_url=args.api_url,
        webhook_url=args.webhook_url,
        dry_run=args.dry_run,
        days=args.days,
        source=args.source,
    )


if __name__ == "__main__":
    sys.exit(main())
