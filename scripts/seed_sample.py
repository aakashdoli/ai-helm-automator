"""Seed synthetic SAMPLE DATA events into SQLite for demonstrating the AI Value dashboard.

All seeded rows are strictly tagged with source='sample' and NEVER touch source='real' rows.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.events import EventStore

# Deterministic synthetic dataset representing 6 weeks of platform team usage.
SAMPLE_FIX_SPECS: list[dict] = [
    # Week -5
    {"days_ago": 35, "service": "payment-service", "team": "payments", "model": "gemini-3.5-flash-lite", "errors": ["image_tag", "resources_requests"], "ms": 480, "tokens": 390, "passed": True, "decision": "accepted", "reason": None, "review_s": 42.0, "pr_status": "merged"},
    {"days_ago": 34, "service": "cart-service", "team": "checkout", "model": "gemini-3.5-flash-lite", "errors": ["liveness_probe", "readiness_probe"], "ms": 530, "tokens": 440, "passed": True, "decision": "rejected", "reason": "wrong value", "review_s": 55.0, "pr_status": None},
    {"days_ago": 33, "service": "user-service", "team": "identity", "model": "gemini-3.8-flash", "errors": ["resources_limits", "security_context"], "ms": 620, "tokens": 510, "passed": True, "decision": "edited_then_accepted", "reason": None, "review_s": 78.0, "pr_status": "merged"},
    {"days_ago": 31, "service": "order-service", "team": "payments", "model": "gemini-3.5-flash-lite", "errors": ["security_context", "readiness_probe"], "ms": 510, "tokens": 430, "passed": True, "decision": "rejected", "reason": "unsafe", "review_s": 64.0, "pr_status": None},
    # Week -4
    {"days_ago": 28, "service": "inventory-service", "team": "fulfillment", "model": "gemini-3.5-flash-lite", "errors": ["replica_count", "image_tag"], "ms": 410, "tokens": 360, "passed": True, "decision": "accepted", "reason": None, "review_s": 31.0, "pr_status": "merged"},
    {"days_ago": 27, "service": "notification-service", "team": "platform", "model": "gemini-3.8-flash", "errors": ["resources", "liveness_probe"], "ms": 670, "tokens": 580, "passed": True, "decision": "edited_then_accepted", "reason": None, "review_s": 95.0, "pr_status": "merged"},
    {"days_ago": 26, "service": "auth-service", "team": "identity", "model": "gemini-3.5-flash-lite", "errors": ["liveness_probe", "resources"], "ms": 590, "tokens": 490, "passed": True, "decision": "rejected", "reason": "wrong value", "review_s": 48.0, "pr_status": None},
    {"days_ago": 25, "service": "search-service", "team": "checkout", "model": "gemini-3.5-flash-lite", "errors": ["resources_limits", "readiness_probe"], "ms": 470, "tokens": 410, "passed": True, "decision": "accepted", "reason": None, "review_s": 38.0, "pr_status": "merged"},
    {"days_ago": 24, "service": "shipping-service", "team": "fulfillment", "model": "gemini-3.8-flash", "errors": ["image_tag", "security_context"], "ms": 540, "tokens": 470, "passed": True, "decision": "accepted", "reason": None, "review_s": 2400.0, "pr_status": "merged"},  # >30m outlier
    # Week -3
    {"days_ago": 21, "service": "analytics-worker", "team": "data", "model": "gemini-3.5-flash-lite", "errors": ["resources_requests", "liveness_probe", "readiness_probe"], "ms": 610, "tokens": 520, "passed": True, "decision": "rejected", "reason": "not needed", "review_s": 51.0, "pr_status": None},
    {"days_ago": 20, "service": "payment-service", "team": "payments", "model": "gemini-3.8-flash", "errors": ["image_tag"], "ms": 430, "tokens": 350, "passed": True, "decision": "accepted", "reason": None, "review_s": 26.0, "pr_status": "merged"},
    {"days_ago": 19, "service": "order-service", "team": "payments", "model": "gemini-3.5-flash-lite", "errors": ["security_context"], "ms": 490, "tokens": 400, "passed": True, "decision": "edited_then_accepted", "reason": None, "review_s": 72.0, "pr_status": "closed"},
    {"days_ago": 18, "service": "cart-service", "team": "checkout", "model": "gemini-3.8-flash", "errors": ["resources_requests", "resources_limits"], "ms": 560, "tokens": 460, "passed": True, "decision": "accepted", "reason": None, "review_s": 35.0, "pr_status": "merged"},
    {"days_ago": 17, "service": "auth-service", "team": "identity", "model": "gemini-3.5-flash-lite", "errors": ["liveness_probe"], "ms": 720, "tokens": 640, "passed": False, "decision": "rejected", "reason": "wrong value", "review_s": 44.0, "pr_status": None},
    # Week -2
    {"days_ago": 14, "service": "user-service", "team": "identity", "model": "gemini-3.8-flash", "errors": ["resources_limits"], "ms": 440, "tokens": 370, "passed": True, "decision": "accepted", "reason": None, "review_s": 29.0, "pr_status": "merged"},
    {"days_ago": 13, "service": "shipping-service", "team": "fulfillment", "model": "gemini-3.5-flash-lite", "errors": ["image_tag", "security_context"], "ms": 500, "tokens": 415, "passed": True, "decision": "accepted", "reason": None, "review_s": 39.0, "pr_status": "merged"},
    {"days_ago": 12, "service": "notification-service", "team": "platform", "model": "gemini-3.5-flash-lite", "errors": ["liveness_probe", "readiness_probe"], "ms": 550, "tokens": 480, "passed": True, "decision": "rejected", "reason": "wrong value", "review_s": 61.0, "pr_status": None},
    {"days_ago": 11, "service": "search-service", "team": "checkout", "model": "gemini-3.8-flash", "errors": ["readiness_probe"], "ms": 495, "tokens": 420, "passed": True, "decision": "edited_then_accepted", "reason": None, "review_s": 66.0, "pr_status": "merged"},
    {"days_ago": 10, "service": "analytics-worker", "team": "data", "model": "gemini-3.5-flash-lite", "errors": ["resources_requests"], "ms": 460, "tokens": 385, "passed": True, "decision": "accepted", "reason": None, "review_s": 34.0, "pr_status": "merged"},
    {"days_ago": 9, "service": "inventory-service", "team": "fulfillment", "model": "gemini-3.5-flash-lite", "errors": ["replica_count"], "ms": 390, "tokens": 310, "passed": True, "decision": "accepted", "reason": None, "review_s": 22.0, "pr_status": "merged"},
    # Week -1
    {"days_ago": 6, "service": "payment-service", "team": "payments", "model": "gemini-3.8-flash", "errors": ["resources_requests", "image_tag"], "ms": 450, "tokens": 395, "passed": True, "decision": "accepted", "reason": None, "review_s": 33.0, "pr_status": "merged"},
    {"days_ago": 5, "service": "order-service", "team": "payments", "model": "gemini-3.5-flash-lite", "errors": ["security_context"], "ms": 520, "tokens": 430, "passed": True, "decision": "accepted", "reason": None, "review_s": 47.0, "pr_status": "open"},
    {"days_ago": 4, "service": "cart-service", "team": "checkout", "model": "gemini-3.5-flash-lite", "errors": ["liveness_probe"], "ms": 580, "tokens": 470, "passed": True, "decision": "rejected", "reason": "other", "review_s": 52.0, "pr_status": None},
    {"days_ago": 3, "service": "auth-service", "team": "identity", "model": "gemini-3.8-flash", "errors": ["resources_limits", "security_context"], "ms": 540, "tokens": 460, "passed": True, "decision": "edited_then_accepted", "reason": None, "review_s": 83.0, "pr_status": "open"},
    # Current week (includes pending fixes)
    {"days_ago": 2, "service": "user-service", "team": "identity", "model": "gemini-3.5-flash-lite", "errors": ["resources_limits"], "ms": 430, "tokens": 360, "passed": True, "decision": "accepted", "reason": None, "review_s": 36.0, "pr_status": "open"},
    {"days_ago": 1, "service": "search-service", "team": "checkout", "model": "gemini-3.8-flash", "errors": ["image_tag", "readiness_probe"], "ms": 475, "tokens": 405, "passed": True, "decision": "pending", "reason": None, "review_s": None, "pr_status": None},
    {"days_ago": 0, "service": "shipping-service", "team": "fulfillment", "model": "gemini-3.5-flash-lite", "errors": ["liveness_probe", "security_context"], "ms": 515, "tokens": 445, "passed": True, "decision": "pending", "reason": None, "review_s": None, "pr_status": None},
]


def seed_sample_events(db_path: str | Path | None = None, reset: bool = True) -> int:
    """Populate deterministic SAMPLE DATA rows without modifying real events."""
    store = EventStore(db_path)
    if reset:
        store.clear_sample_events()

    now = datetime.now(timezone.utc)
    inserted = 0
    for idx, spec in enumerate(SAMPLE_FIX_SPECS, start=1):
        created = (now - timedelta(days=spec["days_ago"], hours=idx % 6)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        pr_url = (
            f"https://github.com/example/sample-repo/pull/{100 + idx}"
            if spec["pr_status"] is not None
            else None
        )
        store.record_fix(
            fix_id=f"sample-{idx:03d}",
            created_at=created,
            service_name=spec["service"],
            team_name=spec["team"],
            model_name=spec["model"],
            error_types=spec["errors"],
            response_time_ms=spec["ms"],
            token_count=spec["tokens"],
            passed_schema=spec["passed"],
            decision=spec["decision"],
            reject_reason=spec["reason"],
            review_time_seconds=spec["review_s"],
            pr_url=pr_url,
            pr_status=spec["pr_status"],
            source="sample",
        )
        inserted += 1

    return inserted


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Seed synthetic SAMPLE DATA events for the AI Value dashboard."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Optional SQLite database path (defaults to EVENTS_DB_PATH or state/events.db).",
    )
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="Do not clear existing sample events before seeding.",
    )
    args = parser.parse_args()

    count = seed_sample_events(db_path=args.db_path, reset=not args.no_reset)
    print(f"Seeded {count} SAMPLE DATA events (source='sample'). Real events were not touched.")


if __name__ == "__main__":
    main()
