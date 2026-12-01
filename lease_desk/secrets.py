"""Secrets come from the environment, a file, or the OS keyring. Never from the repo.

Lookup order for a secret NAME (first source that is set wins):
  1. environment variable NAME (empty counts as unset)
  2. file whose path is in NAME_FILE
  3. OS keyring, service "lease-desk", username NAME
     (skipped when LEASE_DESK_KEYRING is 0/false/no/off)

The keyring package is imported only when step 3 is reached, so tests and CI
never touch a real keyring.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

SERVICE = "lease-desk"
KEYRING_SWITCH = "LEASE_DESK_KEYRING"
_OFF = {"0", "false", "no", "off"}


class SecretNotFoundError(LookupError):
    """Raised by require_secret when no source provides the secret."""


class SecretFileError(OSError):
    """NAME_FILE is set but the file cannot be read. A typo here should be loud."""


def _keyring_get(service: str, name: str) -> str | None:
    try:
        import keyring
        from keyring.errors import KeyringError
    except ImportError:
        return None
    try:
        return keyring.get_password(service, name)
    except KeyringError:
        return None


def lookup(name: str, environ: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """Return (value, source) where source is "env", "file", "keyring" or None."""
    env = os.environ if environ is None else environ

    value = env.get(name, "").strip()
    if value:
        return value, "env"

    file_path = env.get(f"{name}_FILE", "").strip()
    if file_path:
        try:
            value = Path(file_path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SecretFileError(f"{name}_FILE is set but not readable: {exc.strerror}") from exc
        if value:
            return value, "file"

    if env.get(KEYRING_SWITCH, "").strip().lower() not in _OFF:
        value = (_keyring_get(SERVICE, name) or "").strip()
        if value:
            return value, "keyring"

    return None, None


def get_secret(name: str, environ: Mapping[str, str] | None = None) -> str | None:
    return lookup(name, environ)[0]


def require_secret(name: str, environ: Mapping[str, str] | None = None) -> str:
    value = get_secret(name, environ)
    if value is None:
        raise SecretNotFoundError(
            f"{name} is not set. Set the environment variable {name}, "
            f"or {name}_FILE to a file containing it, "
            f'or store it in the OS keyring under service "{SERVICE}".'
        )
    return value
