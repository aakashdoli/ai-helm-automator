"""Tests for masking sensitive values before LLM calls and restoring them after."""

from __future__ import annotations

import copy

from src.compliance import safe_merge
from src.secrets import mask_secrets, unmask_secrets


def test_mask_and_unmask_preserves_secrets_and_structure() -> None:
    original = {
        "replicaCount": 2,
        "securityContext": {"runAsNonRoot": True, "runAsUser": 1000},
        "database": {
            "host": "db.internal",
            "user": "app_user",
            "password": "super-secret-password",
        },
        "secrets": {
            "jwtToken": "my-jwt-signing-key",
            "apiKey": "live-key-999",
        },
        "external": {
            "github": "ghp_1234567890abcdefghij1234567890",
            "note": "normal text",
        },
    }
    snapshot = copy.deepcopy(original)

    masked, secret_map = mask_secrets(original)

    # Original input is never mutated.
    assert original == snapshot

    # Non-sensitive fields stay readable.
    assert masked["replicaCount"] == 2
    assert masked["securityContext"] == {"runAsNonRoot": True, "runAsUser": 1000}
    assert masked["database"]["host"] == "db.internal"
    assert masked["external"]["note"] == "normal text"

    # Sensitive values are replaced with placeholders.
    assert masked["database"]["password"].startswith("__REDACTED_SECRET_")
    assert masked["secrets"]["jwtToken"].startswith("__REDACTED_SECRET_")
    assert masked["secrets"]["apiKey"].startswith("__REDACTED_SECRET_")
    assert masked["external"]["github"].startswith("__REDACTED_SECRET_")
    assert len(secret_map) == 4

    # No secret values remain anywhere in the masked representation.
    masked_str = str(masked)
    assert "super-secret-password" not in masked_str
    assert "my-jwt-signing-key" not in masked_str
    assert "live-key-999" not in masked_str
    assert "ghp_1234567890abcdefghij1234567890" not in masked_str

    # Merging an AI patch and then unmasking restores all original secrets.
    merged = safe_merge(
        masked,
        {
            "resources": {
                "requests": {"cpu": "100m", "memory": "128Mi"},
                "limits": {"cpu": "250m", "memory": "256Mi"},
            }
        },
    )
    restored = unmask_secrets(merged, secret_map)

    assert restored["database"]["password"] == "super-secret-password"
    assert restored["secrets"]["jwtToken"] == "my-jwt-signing-key"
    assert restored["secrets"]["apiKey"] == "live-key-999"
    assert restored["external"]["github"] == "ghp_1234567890abcdefghij1234567890"
    assert restored["resources"]["limits"]["cpu"] == "250m"
