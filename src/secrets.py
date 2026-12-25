"""Mask sensitive values before sending YAML to an LLM and restore them after."""

from __future__ import annotations

import copy
import re
from typing import Any

SENSITIVE_KEY_KEYWORDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "access_key",
    "credential",
    "client_secret",
    "jwt",
    "dsn",
    "connection_string",
)

SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"^Bearer\s+\S+", re.IGNORECASE),
)

_PLACEHOLDER_TEMPLATE = "__REDACTED_SECRET_{index}__"


def _is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return any(keyword in normalized for keyword in SENSITIVE_KEY_KEYWORDS)


def _is_sensitive_value(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    return any(pattern.search(value) for pattern in SENSITIVE_VALUE_PATTERNS)


def _is_maskable_scalar(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str) and value == "":
        return False
    return isinstance(value, (str, int, float))


def mask_secrets(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return a deep copy of `data` with sensitive values replaced by placeholders.

    Returns `(masked_data, secret_map)` where `secret_map` maps each placeholder
    back to its original value.
    """
    secret_map: dict[str, Any] = {}
    counter = 0

    def next_placeholder(original: Any) -> str:
        nonlocal counter
        counter += 1
        placeholder = _PLACEHOLDER_TEMPLATE.format(index=counter)
        secret_map[placeholder] = original
        return placeholder

    def walk(node: Any, in_sensitive_context: bool) -> Any:
        if isinstance(node, dict):
            masked_dict: dict[str, Any] = {}
            for key, value in node.items():
                key_is_sensitive = in_sensitive_context or _is_sensitive_key(str(key))
                if isinstance(value, (dict, list)):
                    masked_dict[key] = walk(value, key_is_sensitive)
                elif (key_is_sensitive or _is_sensitive_value(value)) and _is_maskable_scalar(value):
                    masked_dict[key] = next_placeholder(value)
                else:
                    masked_dict[key] = copy.deepcopy(value)
            return masked_dict

        if isinstance(node, list):
            masked_list = []
            for item in node:
                if isinstance(item, (dict, list)):
                    masked_list.append(walk(item, in_sensitive_context))
                elif (in_sensitive_context or _is_sensitive_value(item)) and _is_maskable_scalar(item):
                    masked_list.append(next_placeholder(item))
                else:
                    masked_list.append(copy.deepcopy(item))
            return masked_list

        return copy.deepcopy(node)

    masked = walk(data, False)
    return masked, secret_map


def unmask_secrets(data: Any, secret_map: dict[str, Any]) -> Any:
    """Restore placeholders produced by `mask_secrets` back to their original values."""
    if not secret_map:
        return copy.deepcopy(data)

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, str):
            if node in secret_map:
                return copy.deepcopy(secret_map[node])
            restored = node
            for placeholder, original in secret_map.items():
                if placeholder in restored:
                    restored = restored.replace(placeholder, str(original))
            return restored
        return copy.deepcopy(node)

    return walk(data)
