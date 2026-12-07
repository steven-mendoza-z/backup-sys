#!/usr/bin/env python3
"""Build a backup-sys EnvironmentFile from a non-secret service profile and secrets."""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import yaml


class UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def _construct_mapping(loader: UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, (str, int, float, bool, type(None))):
            raise ValueError("profile mapping keys must be scalar values")
        if key in mapping:
            raise ValueError(f"profile contains duplicate key {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)

IDENTIFIER_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]+$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]*$")
PORT_MIN = 1
PORT_MAX = 65535
PROFILE_KEYS = {"version", "service_id", "database", "storage", "policy"}
DATABASE_KEYS = {"engine", "mode", "compose", "databases"}
COMPOSE_KEYS = {"directory", "file", "env_file"}
DB_KEYS = {"alias", "name", "user", "host", "port", "service", "password_env"}
STORAGE_KEYS = {"provider", "bucket", "prefix", "region", "endpoint_url"}
POLICY_KEYS = {"frequency", "interval_seconds", "local_retention_count"}
SECRET_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
def require_mapping(value: object, label: str, allowed: set[str]) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"profile.{label} must be a mapping")
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"profile.{label} has unsupported keys: {', '.join(sorted(map(str, unknown)))}")
    return value


def require_string(value: object, label: str, *, optional: bool = False) -> str:
    if optional and value in (None, ""):
        return ""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} must be a non-empty string without surrounding whitespace")
    if any(not char.isprintable() or char in "'\"\\\r\n\x00" for char in value):
        raise ValueError(f"{label} contains unsupported characters")
    return value


def require_int(value: object, label: str, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f"at least {minimum}"
        raise ValueError(f"{label} must be an integer in {bound}")
    return value


def parse_secrets(path: Path) -> dict[str, str]:
    try:
        content = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("profile_secrets must be a readable UTF-8 KEY=value file") from exc
    if "\x00" in content or "\r" in content:
        raise ValueError("profile_secrets cannot contain NUL or CR characters")
    values: dict[str, str] = {}
    for number, line in enumerate(content.split("\n"), 1):
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if "=" not in line:
            raise ValueError(f"profile_secrets line {number} must be KEY=value")
        key, value = line.split("=", 1)
        if not SECRET_KEY_RE.fullmatch(key) or key in values:
            raise ValueError(f"profile_secrets line {number} has an invalid or duplicate key")
        if value != value.strip() or any(char in value for char in "'\"\\") or (value and not value.isprintable()):
            raise ValueError(f"profile_secrets line {number} has unsupported quoting or whitespace")
        if not value:
            raise ValueError(f"profile_secrets line {number} must not have an empty value")
        values[key] = value
    return values


def load_profile(profile_path: Path, caller_root: Path) -> dict:
    if profile_path.is_absolute():
        raise ValueError("profile_path must be relative to the caller repository")
    root = caller_root.resolve()
    path = (root / profile_path).resolve()
    if root not in path.parents or not path.is_file():
        raise ValueError("profile_path must name a file inside the caller repository")
    try:
        value = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError("service profile must be valid UTF-8 YAML") from exc
    return require_mapping(value, "", PROFILE_KEYS)


def build_config(profile: dict, secrets: dict[str, str]) -> tuple[dict[str, str], str, int]:
    if type(profile.get("version")) is not int or profile["version"] != 1:
        raise ValueError("profile.version must be 1")
    service_id = require_string(profile.get("service_id"), "profile.service_id")
    if not IDENTIFIER_RE.fullmatch(service_id):
        raise ValueError("profile.service_id has an invalid format")

    database = require_mapping(profile.get("database"), "database", DATABASE_KEYS)
    engine = require_string(database.get("engine"), "profile.database.engine")
    if engine != "postgresql":
        raise ValueError("profile.database.engine must be postgresql; no other engine is currently supported")
    mode = require_string(database.get("mode"), "profile.database.mode")
    if mode not in {"tcp", "docker-compose"}:
        raise ValueError("profile.database.mode must be tcp or docker-compose")

    databases = database.get("databases")
    if not isinstance(databases, list) or not databases:
        raise ValueError("profile.database.databases must contain at least one database")
    aliases: list[str] = []
    seen_aliases: set[str] = set()
    secret_keys: set[str] = set()
    config: dict[str, str] = {
        "BACKUP_EXECUTION_MODE": mode,
    }
    compose = database.get("compose")
    if mode == "docker-compose":
        compose = require_mapping(compose, "database.compose", COMPOSE_KEYS)
        directory = require_string(compose.get("directory"), "profile.database.compose.directory")
        if not Path(directory).is_absolute():
            raise ValueError("profile.database.compose.directory must be an absolute path on the target host")
        config["BACKUP_COMPOSE_DIRECTORY"] = directory
        config["BACKUP_COMPOSE_FILE"] = require_string(
            compose.get("file", "docker-compose.yml"), "profile.database.compose.file"
        )
        env_file = require_string(compose.get("env_file"), "profile.database.compose.env_file", optional=True)
        if env_file:
            if not Path(env_file).is_absolute():
                raise ValueError("profile.database.compose.env_file must be an absolute path on the target host")
            config["BACKUP_COMPOSE_ENV_FILE"] = env_file
    elif compose is not None:
        raise ValueError("profile.database.compose is allowed only in docker-compose mode")

    for index, item in enumerate(databases):
        db = require_mapping(item, f"database.databases[{index}]", DB_KEYS)
        alias = require_string(db.get("alias"), f"profile.database.databases[{index}].alias")
        if not ALIAS_RE.fullmatch(alias):
            raise ValueError(f"database alias {alias!r} has an invalid format")
        env_alias = alias.upper().replace("-", "_")
        if env_alias in seen_aliases:
            raise ValueError("database aliases must be unique after environment-variable normalization")
        seen_aliases.add(env_alias)
        aliases.append(alias)
        prefix = f"BACKUP_DB_{env_alias}_"
        config[prefix + "NAME"] = require_string(db.get("name"), f"database {alias}.name")
        config[prefix + "USER"] = require_string(db.get("user"), f"database {alias}.user")
        if mode == "docker-compose":
            config[prefix + "SERVICE"] = require_string(db.get("service"), f"database {alias}.service")
            password_env = require_string(
                db.get("password_env", "POSTGRES_PASSWORD"), f"database {alias}.password_env"
            )
            if not SECRET_KEY_RE.fullmatch(password_env):
                raise ValueError(f"database {alias}.password_env must be an environment variable name")
            config[prefix + "PASSWORD_ENV"] = password_env
            forbidden = {"host", "port"} & set(db)
            if forbidden:
                raise ValueError(f"database {alias} cannot define host or port in docker-compose mode")
        else:
            host = require_string(db.get("host"), f"database {alias}.host")
            if not HOST_RE.fullmatch(host):
                try:
                    ipaddress.ip_address(host)
                except ValueError as exc:
                    raise ValueError(f"database {alias}.host must be a DNS name or IP address") from exc
            port = require_int(db.get("port", 5432), f"database {alias}.port", PORT_MIN, PORT_MAX)
            config[prefix + "HOST"] = host
            config[prefix + "PORT"] = str(port)
            forbidden = {"service", "password_env"} & set(db)
            if forbidden:
                raise ValueError(f"database {alias} cannot define service or password_env in tcp mode")
            secret_keys.add(prefix + "PASSWORD")

    config["BACKUP_DATABASES"] = ",".join(aliases)

    storage = require_mapping(profile.get("storage", {}), "storage", STORAGE_KEYS)
    provider = require_string(storage.get("provider", ""), "profile.storage.provider", optional=True).lower()
    bucket = require_string(storage.get("bucket"), "profile.storage.bucket", optional=True)
    prefix = require_string(storage.get("prefix"), "profile.storage.prefix", optional=True)
    endpoint = require_string(storage.get("endpoint_url"), "profile.storage.endpoint_url", optional=True)
    region = require_string(storage.get("region"), "profile.storage.region", optional=True)
    if provider not in {"", "s3", "r2", "gcs"}:
        raise ValueError("profile.storage.provider must be empty, s3, r2, or gcs")
    if bool(provider) != bool(bucket):
        raise ValueError("profile.storage.provider and bucket must both be set or both be empty")
    if provider == "r2":
        parsed = urlparse(endpoint)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("profile.storage.endpoint_url must be an HTTPS URL for R2")
        config["R2_ENDPOINT_URL"] = endpoint
    elif endpoint:
        raise ValueError("profile.storage.endpoint_url is supported only for r2")
    if region and provider not in {"s3", "r2"}:
        raise ValueError("profile.storage.region is supported only for s3 or r2")
    if provider:
        config["BACKUP_STORAGE_PROVIDER"] = provider
        config["BACKUP_STORAGE_BUCKET"] = bucket
    if region:
        config["AWS_DEFAULT_REGION"] = region
    if prefix:
        config["BACKUP_STORAGE_PREFIX"] = prefix.strip("/")
    if provider in {"s3", "r2"}:
        secret_keys.update({"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"})
        if "AWS_SESSION_TOKEN" in secrets:
            secret_keys.add("AWS_SESSION_TOKEN")

    policy = require_mapping(profile.get("policy"), "policy", POLICY_KEYS)
    frequency = require_string(policy.get("frequency"), "profile.policy.frequency")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", frequency):
        raise ValueError("profile.policy.frequency may contain only letters, numbers, underscores, or hyphens")
    interval = require_int(policy.get("interval_seconds"), "profile.policy.interval_seconds", 3600)
    retention = require_int(policy.get("local_retention_count", 3), "profile.policy.local_retention_count", 1)
    config["BACKUP_INTERVAL_SECONDS"] = str(interval)
    config["BACKUP_LOCAL_RETENTION_COUNT"] = str(retention)

    unknown_secrets = set(secrets) - secret_keys
    if unknown_secrets:
        raise ValueError(f"profile_secrets has keys not used by this profile: {', '.join(sorted(unknown_secrets))}")
    for key in secret_keys:
        if key not in secrets:
            if key.endswith("_PASSWORD") or (provider in {"s3", "r2"}):
                raise ValueError(f"required protected secret is missing: {key}")
            continue
        config[key] = secrets[key]

    return config, frequency, interval


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--caller-root", required=True)
    parser.add_argument("--secrets", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--github-output", required=False)
    args = parser.parse_args()

    try:
        profile = load_profile(Path(args.profile), Path(args.caller_root))
        secrets = parse_secrets(Path(args.secrets))
        config, frequency, interval = build_config(profile, secrets)
        output_path = Path(args.output)
        descriptor = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write("".join(f"{key}={value}\n" for key, value in config.items()))
        if args.github_output:
            with Path(args.github_output).open("a", encoding="utf-8") as output:
                output.write(f"profile_service_id={profile['service_id']}\n")
                output.write(f"profile_frequency={frequency}\n")
                output.write(f"profile_interval_seconds={interval}\n")
        return 0
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
