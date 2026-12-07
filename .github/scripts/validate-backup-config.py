#!/usr/bin/env python3
"""Validate a conservative backup-sys EnvironmentFile and its required settings."""
from __future__ import annotations
import re
import sys
from pathlib import Path

KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MANAGED_KEYS = {"BACKUP_PROJECT", "BACKUP_DIR", "BACKUP_FREQUENCY", "BACKUP_LOCK_FILE"}

def fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1

def main() -> int:
    if len(sys.argv) != 2:
        print("usage: validate-backup-config.py CONFIG_FILE", file=sys.stderr)
        return 2
    try:
        content = Path(sys.argv[1]).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return fail("backup config must be a readable UTF-8 file")
    if "\x00" in content or "\r" in content:
        return fail("backup config cannot contain NUL or CR characters")
    values: dict[str, str] = {}
    for number, line in enumerate(content.split("\n"), 1):
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if "=" not in line:
            return fail(f"backup config line {number} must be KEY=value")
        key, value = line.split("=", 1)
        if not KEY_RE.fullmatch(key):
            return fail(f"backup config line {number} has an invalid key")
        if key in MANAGED_KEYS:
            return fail(f"backup config line {number} uses a workflow-managed key")
        if key in values:
            return fail(f"backup config line {number} duplicates a key")
        if value != value.strip() or any(c in value for c in "'\\\""):
            return fail(f"backup config line {number} has unsupported quoting or whitespace")
        if value and not value.isprintable():
            return fail(f"backup config line {number} must contain printable single-line values")
        values[key] = value
    if not values:
        return fail("backup config must contain at least one setting")
    aliases = [part.strip() for part in values.get("BACKUP_DATABASES", "").split(",")]
    if not aliases or any(not ALIAS_RE.fullmatch(alias) for alias in aliases):
        return fail("BACKUP_DATABASES must contain comma-separated valid aliases")
    normalized = [alias.upper().replace("-", "_") for alias in aliases]
    if len(set(normalized)) != len(normalized):
        return fail("BACKUP_DATABASES contains aliases that map to the same setting names")
    mode = values.get("BACKUP_EXECUTION_MODE", "tcp")
    if mode not in {"tcp", "docker-compose"}:
        return fail("BACKUP_EXECUTION_MODE must be tcp or docker-compose")
    if mode == "docker-compose" and not values.get("BACKUP_COMPOSE_DIRECTORY", "").startswith("/"):
        return fail("BACKUP_COMPOSE_DIRECTORY must be an absolute path in docker-compose mode")
    for alias in normalized:
        prefix = f"BACKUP_DB_{alias}_"
        required = ("NAME", "USER", "SERVICE") if mode == "docker-compose" else ("NAME", "USER", "HOST", "PASSWORD")
        for suffix in required:
            if not values.get(prefix + suffix):
                return fail(f"{prefix + suffix} is required for {mode} mode")
        port = values.get(prefix + "PORT", "5432")
        if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
            return fail(f"{prefix}PORT must be an integer from 1 to 65535")
        if not ENV_NAME_RE.fullmatch(values.get(prefix + "PASSWORD_ENV", "POSTGRES_PASSWORD")):
            return fail(f"{prefix}PASSWORD_ENV must be an environment variable name")
    provider = values.get("BACKUP_STORAGE_PROVIDER", "")
    bucket = values.get("BACKUP_STORAGE_BUCKET", "")
    if provider not in {"", "s3", "r2", "gcs"}:
        return fail("BACKUP_STORAGE_PROVIDER must be empty, s3, r2, or gcs")
    if bool(provider) != bool(bucket):
        return fail("BACKUP_STORAGE_PROVIDER and BACKUP_STORAGE_BUCKET must both be set or both be empty")
    if provider == "r2" and not values.get("R2_ENDPOINT_URL"):
        return fail("R2_ENDPOINT_URL is required when BACKUP_STORAGE_PROVIDER=r2")
    for key, minimum in (("BACKUP_LOCAL_RETENTION_COUNT", 1), ("BACKUP_INTERVAL_SECONDS", 60)):
        raw = values.get(key)
        if raw is not None and (not raw.isascii() or not raw.isdecimal() or int(raw) < minimum):
            return fail(f"{key} must be an integer greater than or equal to {minimum}")
    if values.get("BACKUP_RUN_ON_START", "true").lower() not in {"true", "false", "1", "0", "yes", "no"}:
        return fail("BACKUP_RUN_ON_START must be a boolean value")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
