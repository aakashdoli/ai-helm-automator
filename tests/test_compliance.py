"""Tests for schema validation, safe YAML merging, and example microservices."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from src.compliance import (
    get_failed_paths,
    parse_schema,
    parse_yaml,
    safe_merge,
    validate_values,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "data" / "schema.json"
MICROSERVICES_DIR = PROJECT_ROOT / "microservices"


def _load_schema() -> dict:
    return parse_schema(SCHEMA_PATH.read_text(encoding="utf-8"))


def test_parse_yaml_valid_empty_and_invalid() -> None:
    assert parse_yaml("replicaCount: 2\n") == {"replicaCount": 2}
    assert parse_yaml("") == {}
    assert parse_yaml("   \n") == {}

    with pytest.raises(ValueError, match="Invalid YAML"):
        parse_yaml("replicaCount: [1, 2\n")

    with pytest.raises(ValueError, match="mapping"):
        parse_yaml("- item1\n- item2\n")


def test_parse_schema_invalid() -> None:
    with pytest.raises(ValueError, match="Invalid JSON"):
        parse_schema("{not valid json")

    with pytest.raises(ValueError, match="object"):
        parse_schema("[]")

    with pytest.raises(ValueError, match="Invalid JSON schema"):
        parse_schema('{"type": "not-a-valid-type"}')


def test_validate_values_rejects_latest_tag_and_root_user() -> None:
    schema = _load_schema()
    values = {
        "replicaCount": 0,
        "image": {"repository": "ghcr.io/acme/demo", "tag": "latest"},
        "resources": {
            "requests": {"cpu": "100m", "memory": "128Mi"},
            "limits": {"cpu": "250m", "memory": "256Mi"},
        },
        "livenessProbe": {"httpGet": {"path": "/healthz", "port": 8080}},
        "readinessProbe": {"httpGet": {"path": "/readyz", "port": 8080}},
        "securityContext": {"runAsNonRoot": False, "runAsUser": 0},
    }

    issues = validate_values(values, schema)
    error_types = {issue.error_type for issue in issues}
    failed_paths = get_failed_paths(issues)

    assert "replica_count" in error_types
    assert "image_tag" in error_types
    assert "security_context" in error_types
    assert ("replicaCount",) in failed_paths
    assert ("image", "tag") in failed_paths
    assert ("securityContext", "runAsNonRoot") in failed_paths
    assert ("securityContext", "runAsUser") in failed_paths


def test_safe_merge_preserves_valid_existing_values_and_adds_missing() -> None:
    current = {
        "replicaCount": 3,
        "image": {"repository": "ghcr.io/acme/my-app", "tag": "1.2.3"},
        "resources": {"limits": {"cpu": "500m", "memory": "512Mi"}},
        "customSetting": "keep-this",
    }
    original_snapshot = copy.deepcopy(current)

    # AI tries to overwrite valid existing fields while adding missing ones.
    patch = {
        "replicaCount": 1,
        "image": {"repository": "evil/override", "tag": "9.9.9"},
        "resources": {
            "requests": {"cpu": "100m", "memory": "128Mi"},
            "limits": {"cpu": "999m", "memory": "999Mi"},
        },
        "customSetting": "overwritten",
        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
    }

    merged = safe_merge(current, patch, failed_paths=set())

    # Inputs were not mutated.
    assert current == original_snapshot

    # Valid existing values were preserved.
    assert merged["replicaCount"] == 3
    assert merged["image"] == {"repository": "ghcr.io/acme/my-app", "tag": "1.2.3"}
    assert merged["resources"]["limits"] == {"cpu": "500m", "memory": "512Mi"}
    assert merged["customSetting"] == "keep-this"

    # Missing fields were added.
    assert merged["resources"]["requests"] == {"cpu": "100m", "memory": "128Mi"}
    assert merged["securityContext"] == {"runAsNonRoot": True, "runAsUser": 1000}


def test_safe_merge_overwrites_only_failed_paths() -> None:
    schema = _load_schema()
    current = {
        "replicaCount": 2,
        "image": {"repository": "ghcr.io/acme/app", "tag": "latest"},
        "resources": {
            "requests": {"cpu": "100m", "memory": "128Mi"},
            "limits": {"cpu": "250m", "memory": "256Mi"},
        },
        "livenessProbe": {"httpGet": {"path": "/healthz", "port": 8080}},
        "readinessProbe": {"httpGet": {"path": "/readyz", "port": 8080}},
        "securityContext": {"runAsNonRoot": False, "runAsUser": 0, "fsGroup": 2000},
    }

    issues = validate_values(current, schema)
    failed_paths = get_failed_paths(issues)

    patch = {
        "image": {"repository": "wrong/repo", "tag": "2.0.0"},
        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "fsGroup": 9999},
    }

    merged = safe_merge(current, patch, failed_paths=failed_paths)

    # Failed fields fixed:
    assert merged["image"]["tag"] == "2.0.0"
    assert merged["securityContext"]["runAsNonRoot"] is True
    assert merged["securityContext"]["runAsUser"] == 1000

    # Valid sibling fields preserved:
    assert merged["image"]["repository"] == "ghcr.io/acme/app"
    assert merged["securityContext"]["fsGroup"] == 2000
    assert validate_values(merged, schema) == []


def test_safe_merge_handles_non_dict_existing_value() -> None:
    schema = _load_schema()
    current = {
        "replicaCount": 2,
        "image": {"repository": "ghcr.io/acme/notification-service", "tag": "1.9.0"},
        "resources": "unconfigured",
        "customScalar": "leave-me-alone",
    }

    issues = validate_values(current, schema)
    failed_paths = get_failed_paths(issues)
    assert ("resources",) in failed_paths

    patch = {
        "resources": {
            "requests": {"cpu": "100m", "memory": "128Mi"},
            "limits": {"cpu": "250m", "memory": "256Mi"},
        },
        # Trying to replace a valid non-dict with a dict must NOT crash or overwrite.
        "customScalar": {"nested": "bad"},
    }

    merged = safe_merge(current, patch, failed_paths=failed_paths)

    assert merged["resources"] == patch["resources"]
    assert merged["customScalar"] == "leave-me-alone"


def test_example_microservices_cover_compliant_and_diverse_failures() -> None:
    schema = _load_schema()
    service_files = sorted(MICROSERVICES_DIR.glob("*/values.yaml"))

    assert 10 <= len(service_files) <= 12

    compliant_services: list[str] = []
    non_compliant_services: dict[str, set[str]] = {}
    all_error_types: set[str] = set()

    for values_file in service_files:
        service_name = values_file.parent.name
        values = parse_yaml(values_file.read_text(encoding="utf-8"))
        issues = validate_values(values, schema)
        if not issues:
            compliant_services.append(service_name)
        else:
            types = {issue.error_type for issue in issues}
            non_compliant_services[service_name] = types
            all_error_types.update(types)

    assert len(compliant_services) == 2
    assert set(compliant_services) == {"billing-service", "catalog-service"}
    assert len(non_compliant_services) == 10

    # Ensure our examples exercise all major schema rules.
    for expected_type in (
        "image_tag",
        "resources_requests",
        "resources_limits",
        "liveness_probe",
        "readiness_probe",
        "security_context",
        "replica_count",
    ):
        assert expected_type in all_error_types
