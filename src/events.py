"""SQLite usage tracking and metric calculations for AI Helm fixes.

Privacy rule: never store YAML content, secrets/keys, or personal names.
"""

from __future__ import annotations

import json
import os
import sqlite3
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DECISIONS: tuple[str, ...] = (
    "pending",
    "accepted",
    "edited_then_accepted",
    "rejected",
)
FINAL_DECISIONS: tuple[str, ...] = (
    "accepted",
    "edited_then_accepted",
    "rejected",
)
ACCEPTED_DECISIONS: tuple[str, ...] = (
    "accepted",
    "edited_then_accepted",
)
REJECT_REASONS: tuple[str, ...] = (
    "wrong value",
    "not needed",
    "unsafe",
    "other",
)
PR_STATUSES: tuple[str, ...] = (
    "open",
    "merged",
    "closed",
)
SOURCES: tuple[str, ...] = (
    "real",
    "sample",
    "test",
)

MAX_REVIEW_TIME_SECONDS = 30 * 60  # Exclude reviews > 30 minutes (walked away).
DEFAULT_DB_PATH = "state/events.db"


class DecisionConflictError(RuntimeError):
    """Raised when attempting to decide a fix that already has a decision."""


def get_db_path() -> Path:
    """Resolve the SQLite database path from EVENTS_DB_PATH."""
    return Path(os.getenv("EVENTS_DB_PATH", DEFAULT_DB_PATH).strip() or DEFAULT_DB_PATH)


def get_manual_fix_time_seconds() -> float | None:
    """Read optional measured manual fix time in seconds from MANUAL_FIX_TIME_SECONDS.

    Returns None until the user has measured it and set a positive number.
    """
    raw = os.getenv("MANUAL_FIX_TIME_SECONDS", "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value > 0 else None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "fix_id": row["fix_id"],
        "created_at": row["created_at"],
        "service_name": row["service_name"],
        "team_name": row["team_name"],
        "model_name": row["model_name"],
        "error_types": json.loads(row["error_types_json"]),
        "response_time_ms": row["response_time_ms"],
        "token_count": row["token_count"],
        "passed_schema": bool(row["passed_schema"]),
        "decision": row["decision"],
        "reject_reason": row["reject_reason"],
        "review_time_seconds": row["review_time_seconds"],
        "pr_url": row["pr_url"],
        "pr_status": row["pr_status"],
        "source": row["source"],
    }


def _validate_decision_fields(
    decision: str,
    reject_reason: str | None,
    review_time_seconds: float | None,
    pr_status: str | None,
) -> None:
    if decision not in DECISIONS:
        raise ValueError(f"Invalid decision '{decision}'. Must be one of {DECISIONS}.")

    if decision == "rejected":
        if reject_reason not in REJECT_REASONS:
            raise ValueError(
                f"Rejected fixes require reject_reason in {REJECT_REASONS}, got '{reject_reason}'."
            )
    elif reject_reason is not None:
        raise ValueError("reject_reason is only allowed when decision is 'rejected'.")

    if review_time_seconds is not None and review_time_seconds < 0:
        raise ValueError("review_time_seconds cannot be negative.")

    if pr_status is not None and pr_status not in PR_STATUSES:
        raise ValueError(f"Invalid pr_status '{pr_status}'. Must be one of {PR_STATUSES}.")


class EventStore:
    """Small SQLite wrapper owned exclusively by the FastAPI backend."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_db_path()
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fix_events (
                    fix_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    service_name TEXT NOT NULL,
                    team_name TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    error_types_json TEXT NOT NULL,
                    response_time_ms INTEGER NOT NULL,
                    token_count INTEGER,
                    passed_schema INTEGER NOT NULL,
                    decision TEXT NOT NULL DEFAULT 'pending',
                    reject_reason TEXT,
                    review_time_seconds REAL,
                    pr_url TEXT,
                    pr_status TEXT,
                    source TEXT NOT NULL DEFAULT 'real'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fix_events_source_created "
                "ON fix_events(source, created_at)"
            )

    def record_fix(
        self,
        *,
        service_name: str,
        team_name: str,
        model_name: str,
        error_types: list[str],
        response_time_ms: int,
        token_count: int | None,
        passed_schema: bool,
        decision: str = "pending",
        reject_reason: str | None = None,
        review_time_seconds: float | None = None,
        pr_url: str | None = None,
        pr_status: str | None = None,
        source: str = "real",
        fix_id: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        """Insert a new AI fix usage event into SQLite."""
        if source not in SOURCES:
            raise ValueError(f"Invalid source '{source}'. Must be one of {SOURCES}.")
        if response_time_ms < 0:
            raise ValueError("response_time_ms cannot be negative.")
        if token_count is not None and token_count < 0:
            raise ValueError("token_count cannot be negative.")

        _validate_decision_fields(decision, reject_reason, review_time_seconds, pr_status)

        clean_fix_id = fix_id or uuid.uuid4().hex
        timestamp = created_at or _utc_now_iso()
        unique_error_types = sorted({str(err).strip() for err in error_types if str(err).strip()})

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fix_events (
                    fix_id, created_at, service_name, team_name, model_name,
                    error_types_json, response_time_ms, token_count, passed_schema,
                    decision, reject_reason, review_time_seconds, pr_url, pr_status, source
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_fix_id,
                    timestamp,
                    service_name.strip() or "unknown",
                    team_name.strip() or "platform",
                    model_name.strip() or "unknown",
                    json.dumps(unique_error_types),
                    int(response_time_ms),
                    int(token_count) if token_count is not None else None,
                    1 if passed_schema else 0,
                    decision,
                    reject_reason,
                    float(review_time_seconds) if review_time_seconds is not None else None,
                    pr_url,
                    pr_status,
                    source,
                ),
            )

        saved = self.get_event(clean_fix_id)
        assert saved is not None
        return saved

    def get_event(self, fix_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM fix_events WHERE fix_id = ?",
                (fix_id,),
            ).fetchone()
        return _row_to_event(row) if row is not None else None

    def update_decision(
        self,
        fix_id: str,
        *,
        decision: str,
        review_time_seconds: float | None = None,
        reject_reason: str | None = None,
        pr_url: str | None = None,
        pr_status: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically claim and record a decision for a pending fix.

        Raises DecisionConflictError if the fix was already decided, preserving the
        first decision untouched. Returns None if fix_id does not exist.
        """
        if decision not in FINAL_DECISIONS:
            raise ValueError(
                f"Decision update must be one of {FINAL_DECISIONS}, got '{decision}'."
            )
        _validate_decision_fields(decision, reject_reason, review_time_seconds, pr_status)

        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE fix_events
                SET decision = ?,
                    reject_reason = ?,
                    review_time_seconds = ?,
                    pr_url = COALESCE(?, pr_url),
                    pr_status = COALESCE(?, pr_status)
                WHERE fix_id = ? AND decision = 'pending'
                """,
                (
                    decision,
                    reject_reason if decision == "rejected" else None,
                    float(review_time_seconds) if review_time_seconds is not None else None,
                    pr_url,
                    pr_status,
                    fix_id,
                ),
            )
            if cursor.rowcount == 0:
                existing = conn.execute(
                    "SELECT decision FROM fix_events WHERE fix_id = ?",
                    (fix_id,),
                ).fetchone()
                if existing is None:
                    return None
                raise DecisionConflictError(
                    f"Fix event '{fix_id}' was already decided as '{existing['decision']}'."
                )

        return self.get_event(fix_id)

    def release_decision(self, fix_id: str) -> dict[str, Any] | None:
        """Release a claimed decision back to 'pending' if PR creation failed.

        Refuses to release once a PR URL has been attached.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE fix_events
                SET decision = 'pending',
                    reject_reason = NULL,
                    review_time_seconds = NULL,
                    pr_status = NULL
                WHERE fix_id = ? AND pr_url IS NULL
                """,
                (fix_id,),
            )
            if cursor.rowcount == 0:
                existing = conn.execute(
                    "SELECT pr_url FROM fix_events WHERE fix_id = ?",
                    (fix_id,),
                ).fetchone()
                if existing is None:
                    return None
                raise DecisionConflictError(
                    f"Fix event '{fix_id}' already has a PR ({existing['pr_url']}) and cannot be released."
                )

        return self.get_event(fix_id)

    def update_pr_status(
        self,
        fix_id: str,
        *,
        pr_status: str,
        pr_url: str | None = None,
    ) -> dict[str, Any] | None:
        """Update whether an opened PR is open, merged, or closed."""
        if pr_status not in PR_STATUSES:
            raise ValueError(f"Invalid pr_status '{pr_status}'. Must be one of {PR_STATUSES}.")

        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE fix_events
                SET pr_status = ?,
                    pr_url = COALESCE(?, pr_url)
                WHERE fix_id = ?
                """,
                (pr_status, pr_url, fix_id),
            )
            if cursor.rowcount == 0:
                return None

        return self.get_event(fix_id)

    def list_events(
        self,
        *,
        source: str = "real",
        team_name: str | None = None,
        model_name: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Query events for a single source ('real' or 'sample'). Never mixes both."""
        if source not in SOURCES:
            raise ValueError(f"Invalid source '{source}'. Must be one of {SOURCES}.")

        clauses = ["source = ?"]
        params: list[Any] = [source]

        if team_name:
            clauses.append("team_name = ?")
            params.append(team_name)
        if model_name:
            clauses.append("model_name = ?")
            params.append(model_name)
        if start_date:
            clauses.append("created_at >= ?")
            params.append(start_date)
        if end_date:
            # Support both YYYY-MM-DD and full ISO timestamps as inclusive end boundary.
            end_bound = f"{end_date}T23:59:59Z" if len(end_date) == 10 else end_date
            clauses.append("created_at <= ?")
            params.append(end_bound)

        query = (
            "SELECT * FROM fix_events "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC"
        )
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [_row_to_event(row) for row in rows]

    def clear_sample_events(self) -> int:
        """Delete only synthetic sample events, leaving real events untouched."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM fix_events WHERE source = 'sample'")
            return cursor.rowcount


def compute_metrics(
    events: list[dict[str, Any]],
    manual_fix_time_seconds: float | None = None,
) -> dict[str, Any]:
    """Compute standardized AI value metrics from a list of fix events.

    Definitions:
    - Acceptance rate = (accepted + edited_then_accepted) / decided. Pending shown separately.
    - Review time = median of decided reviews <= 30 min (1800s). Excluded count is reported.
    - Estimated time saved per accepted fix = manual_fix_time - median_review_time.
      Until manual_fix_time_seconds is measured and configured, status is 'not measured yet'.
    """
    proposed = len(events)
    pending = sum(1 for e in events if e["decision"] == "pending")
    accepted = sum(1 for e in events if e["decision"] == "accepted")
    edited_then_accepted = sum(1 for e in events if e["decision"] == "edited_then_accepted")
    rejected = sum(1 for e in events if e["decision"] == "rejected")

    accepted_total = accepted + edited_then_accepted
    decided = accepted_total + rejected

    acceptance_rate = (accepted_total / decided) if decided > 0 else None
    acceptance_rate_pct = round(acceptance_rate * 100, 1) if acceptance_rate is not None else None

    passed_schema_count = sum(1 for e in events if e["passed_schema"])
    schema_pass_rate = (passed_schema_count / proposed) if proposed > 0 else None

    # Review time: median of decided fixes, excluding reviews > 30 minutes (1800s).
    included_review_times: list[float] = []
    excluded_review_time_count = 0
    for event in events:
        if event["decision"] not in FINAL_DECISIONS:
            continue
        review_secs = event.get("review_time_seconds")
        if review_secs is None:
            continue
        if review_secs > MAX_REVIEW_TIME_SECONDS:
            excluded_review_time_count += 1
        elif review_secs >= 0:
            included_review_times.append(float(review_secs))

    median_review_time_seconds = (
        round(statistics.median(included_review_times), 2) if included_review_times else None
    )

    # Estimated time saved per accepted fix.
    manual_time = (
        float(manual_fix_time_seconds)
        if manual_fix_time_seconds is not None and manual_fix_time_seconds > 0
        else None
    )
    if manual_time is None:
        estimated_time_saved_status = "not measured yet"
        estimated_time_saved_per_fix_seconds = None
        estimated_total_time_saved_seconds = None
    elif median_review_time_seconds is not None and accepted_total > 0:
        estimated_time_saved_status = "measured"
        estimated_time_saved_per_fix_seconds = round(manual_time - median_review_time_seconds, 2)
        estimated_total_time_saved_seconds = round(
            estimated_time_saved_per_fix_seconds * accepted_total, 2
        )
    else:
        estimated_time_saved_status = "measured"
        estimated_time_saved_per_fix_seconds = None
        estimated_total_time_saved_seconds = None

    # Breakdown by deterministic jsonschema error type.
    error_buckets: dict[str, dict[str, int]] = {}
    for event in events:
        for error_type in event.get("error_types", []):
            bucket = error_buckets.setdefault(
                error_type, {"proposed": 0, "decided": 0, "accepted_total": 0}
            )
            bucket["proposed"] += 1
            if event["decision"] in FINAL_DECISIONS:
                bucket["decided"] += 1
            if event["decision"] in ACCEPTED_DECISIONS:
                bucket["accepted_total"] += 1

    error_type_stats: list[dict[str, Any]] = []
    for error_type, stats in sorted(
        error_buckets.items(), key=lambda item: (-item[1]["proposed"], item[0])
    ):
        rate = (stats["accepted_total"] / stats["decided"]) if stats["decided"] > 0 else None
        error_type_stats.append(
            {
                "error_type": error_type,
                "proposed": stats["proposed"],
                "decided": stats["decided"],
                "accepted_total": stats["accepted_total"],
                "acceptance_rate": rate,
                "acceptance_rate_pct": round(rate * 100, 1) if rate is not None else None,
            }
        )

    reject_reason_counts = {reason: 0 for reason in REJECT_REASONS}
    for event in events:
        if event["decision"] == "rejected" and event.get("reject_reason") in reject_reason_counts:
            reject_reason_counts[event["reject_reason"]] += 1

    pr_status_counts = {status: 0 for status in PR_STATUSES}
    for event in events:
        if event.get("pr_status") in pr_status_counts:
            pr_status_counts[event["pr_status"]] += 1

    # Weekly counts grouped by ISO week Monday (YYYY-MM-DD).
    weekly_buckets: dict[str, dict[str, Any]] = {}
    for event in events:
        created_raw = event.get("created_at")
        if not created_raw:
            continue
        try:
            dt = datetime.fromisoformat(str(created_raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        week_start = (dt - timedelta(days=dt.weekday())).date().isoformat()
        iso_year, iso_week, _ = dt.isocalendar()
        week_label = f"{iso_year}-W{iso_week:02d}"
        bucket = weekly_buckets.setdefault(
            week_start,
            {
                "week_start": week_start,
                "week": week_label,
                "proposed": 0,
                "decided": 0,
                "accepted_total": 0,
                "rejected": 0,
                "pending": 0,
            },
        )
        bucket["proposed"] += 1
        if event["decision"] in FINAL_DECISIONS:
            bucket["decided"] += 1
        if event["decision"] in ACCEPTED_DECISIONS:
            bucket["accepted_total"] += 1
        elif event["decision"] == "rejected":
            bucket["rejected"] += 1
        elif event["decision"] == "pending":
            bucket["pending"] += 1

    fixes_per_week = [weekly_buckets[k] for k in sorted(weekly_buckets.keys())]

    return {
        "proposed": proposed,
        "decided": decided,
        "pending": pending,
        "accepted": accepted,
        "edited_then_accepted": edited_then_accepted,
        "accepted_total": accepted_total,
        "rejected": rejected,
        "acceptance_rate": acceptance_rate,
        "acceptance_rate_pct": acceptance_rate_pct,
        "passed_schema_count": passed_schema_count,
        "schema_pass_rate": schema_pass_rate,
        "median_review_time_seconds": median_review_time_seconds,
        "included_review_time_count": len(included_review_times),
        "excluded_review_time_count": excluded_review_time_count,
        "max_review_time_seconds": MAX_REVIEW_TIME_SECONDS,
        "manual_fix_time_seconds": manual_time,
        "estimated_time_saved_status": estimated_time_saved_status,
        "estimated_time_saved_per_fix_seconds": estimated_time_saved_per_fix_seconds,
        "estimated_total_time_saved_seconds": estimated_total_time_saved_seconds,
        "error_type_stats": error_type_stats,
        "reject_reason_counts": reject_reason_counts,
        "pr_status_counts": pr_status_counts,
        "fixes_per_week": fixes_per_week,
    }
