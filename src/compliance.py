"""Schema validation and safe YAML merging for Helm values files."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any

import yaml
from jsonschema import Draft7Validator
from jsonschema import exceptions as jsonschema_exceptions

_MISSING_PROPERTY_RE = re.compile(r"^'([^']+)' is a required property$")
PLACEHOLDER_RELEASE_TAG = "REPLACE_WITH_RELEASE_TAG"


@dataclass(frozen=True)
class ValidationIssue:
    """Single schema compliance issue reported by jsonschema."""

    path: tuple[str, ...]
    validator: str
    error_type: str
    message: str

    @property
    def path_str(self) -> str:
        return ".".join(self.path) if self.path else "<root>"

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path_str,
            "validator": self.validator,
            "error_type": self.error_type,
            "message": self.message,
        }


def parse_yaml(yaml_content: str) -> dict[str, Any]:
    """Parse Helm values YAML into a dictionary."""
    try:
        parsed = yaml.safe_load(yaml_content)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML syntax: {exc}") from exc

    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("YAML root must be a mapping (key-value object).")
    return parsed


def dump_yaml(data: dict[str, Any]) -> str:
    """Serialize a values dictionary to clean YAML."""
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def parse_schema(schema_content: str) -> dict[str, Any]:
    """Parse and validate a JSON Schema document."""
    try:
        schema = json.loads(schema_content)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON schema: {exc}") from exc

    if not isinstance(schema, dict):
        raise ValueError("JSON schema root must be an object.")

    try:
        Draft7Validator.check_schema(schema)
    except jsonschema_exceptions.SchemaError as exc:
        raise ValueError(f"Invalid JSON schema definition: {exc.message}") from exc

    return schema


def _classify_error(path: tuple[str, ...], validator: str, message: str) -> str:
    """Derive a deterministic, human-readable error type from a jsonschema error."""
    target_path = list(path)
    if validator == "required":
        match = _MISSING_PROPERTY_RE.match(message)
        if match:
            target_path.append(match.group(1))

    if not target_path:
        return f"schema_{validator}"

    top = target_path[0]
    if top == "resources":
        if len(target_path) >= 2 and target_path[1] in ("requests", "limits"):
            return f"resources_{target_path[1]}"
        return "resources"
    if top == "livenessProbe":
        return "liveness_probe"
    if top == "readinessProbe":
        return "readiness_probe"
    if top == "securityContext":
        return "security_context"
    if top == "image":
        if len(target_path) >= 2 and target_path[1] == "tag":
            return "image_tag"
        return "image"
    if top == "replicaCount":
        return "replica_count"

    joined = "_".join(target_path[:2])
    return f"{validator}_{joined}"


def validate_values(values: dict[str, Any], schema: dict[str, Any]) -> list[ValidationIssue]:
    """Validate a Helm values dictionary against a Draft-07 JSON Schema."""
    validator = Draft7Validator(schema)
    raw_errors = sorted(validator.iter_errors(values), key=lambda err: (list(err.path), err.message))

    issues: list[ValidationIssue] = []
    for err in raw_errors:
        path = tuple(str(part) for part in err.path)
        issues.append(
            ValidationIssue(
                path=path,
                validator=err.validator,
                error_type=_classify_error(path, err.validator, err.message),
                message=err.message,
            )
        )
    return issues


def get_failed_paths(issues: list[ValidationIssue]) -> set[tuple[str, ...]]:
    """Return paths whose existing values failed validation and may be replaced.

    `required` errors point to a parent object that is missing a child key, not
    an invalid existing value, so they are excluded to protect valid siblings.
    """
    return {issue.path for issue in issues if issue.validator != "required" and issue.path}


def _merge_recursive(
    current: dict[str, Any],
    patch: dict[str, Any],
    failed_paths: set[tuple[str, ...]],
    prefix: tuple[str, ...],
) -> dict[str, Any]:
    for key, patch_val in patch.items():
        path = prefix + (key,)

        # Missing key: always add it.
        if key not in current:
            current[key] = copy.deepcopy(patch_val)
            continue

        existing_val = current[key]

        # Both are dicts: merge deeper unless the whole dict itself failed type/schema.
        if isinstance(existing_val, dict) and isinstance(patch_val, dict):
            _merge_recursive(existing_val, patch_val, failed_paths, path)
            continue

        # Existing value is present and types differ or scalar differs:
        # only overwrite if this exact path failed schema validation.
        if path in failed_paths:
            current[key] = copy.deepcopy(patch_val)

    return current


def safe_merge(
    current: dict[str, Any],
    patch: dict[str, Any],
    failed_paths: set[tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    """Safely merge an AI patch into existing Helm values.

    Rules:
    - Never mutates `current` or `patch`.
    - Adds missing keys (at root or nested levels).
    - Overwrites an existing key ONLY if its path failed schema validation.
    - Safely handles existing non-dict values when the patch provides a dict.
    """
    if not isinstance(current, dict):
        raise ValueError("Current values must be a dictionary.")
    if not isinstance(patch, dict):
        raise ValueError("Patch must be a dictionary.")

    result = copy.deepcopy(current)
    return _merge_recursive(result, patch, failed_paths or set(), ())


def contains_placeholder(
    yaml_content: str,
    placeholder: str = PLACEHOLDER_RELEASE_TAG,
) -> bool:
    """Return True if raw YAML text contains the unedited release tag placeholder."""
    return placeholder in yaml_content


def find_placeholders(
    values: Any,
    placeholder: str = PLACEHOLDER_RELEASE_TAG,
    prefix: tuple[str, ...] = (),
) -> list[ValidationIssue]:
    """Recursively detect any unedited placeholder string values in parsed YAML."""
    found: list[ValidationIssue] = []
    if isinstance(values, dict):
        for key, val in values.items():
            found.extend(find_placeholders(val, placeholder, prefix + (str(key),)))
    elif isinstance(values, list):
        for idx, item in enumerate(values):
            found.extend(find_placeholders(item, placeholder, prefix + (str(idx),)))
    elif isinstance(values, str) and placeholder in values:
        found.append(
            ValidationIssue(
                path=prefix,
                validator="placeholder",
                error_type="placeholder_value",
                message=(
                    f"Contains placeholder '{placeholder}'. "
                    "Replace it with a real container image tag before opening a PR."
                ),
            )
        )
    return found


def validate_candidate_yaml(yaml_content: str, schema_content: str) -> dict[str, Any]:
    """Validate candidate/edited YAML for syntax, JSON Schema, and placeholders (no AI call)."""
    schema = parse_schema(schema_content)

    try:
        values = parse_yaml(yaml_content)
    except ValueError as exc:
        syntax_issue = ValidationIssue(
            path=(),
            validator="yaml_syntax",
            error_type="yaml_syntax",
            message=str(exc),
        )
        return {
            "valid": False,
            "has_placeholder": contains_placeholder(yaml_content),
            "errors": [syntax_issue.to_dict()],
        }

    schema_issues = validate_values(values, schema)
    placeholder_issues = find_placeholders(values)
    all_issues = schema_issues + placeholder_issues
    return {
        "valid": len(all_issues) == 0,
        "has_placeholder": len(placeholder_issues) > 0,
        "errors": [issue.to_dict() for issue in all_issues],
    }
