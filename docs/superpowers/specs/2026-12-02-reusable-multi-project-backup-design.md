# Reusable multi-project backup deployment design

**Status:** Approved by the user on 2026-12-02; updated following three independent review passes.

## Goal

Allow a consuming project's GitHub Actions workflow to invoke `backup-sys` for one project/environment and server, without requiring this repository to run a deployment workflow itself.

## Architecture

Expose a reusable GitHub Actions workflow via `workflow_call`. It supports three operations:

- `install`: install/update this instance and configure its recurring systemd timer.
- `backup`: execute a one-off backup using the currently installed binary and configuration. It does not download or install a version or alter configuration.
- `install-and-backup`: install/update the instance and timer, then run a one-off backup. If that immediate backup fails, report a failed workflow while leaving the installed timer enabled so scheduled retries continue.

Inputs identify project, environment, host, SSH account, expected SSH host fingerprint, operation, version, architecture (only for install operations), backup label, and timer interval. Version accepts `latest` or a semantic release tag such as `v1.2.3`; prerelease tags are allowed when named exactly. `latest` means GitHub's latest stable published release, excluding drafts and prereleases. Version and architecture are not required or used for `backup`.

Each project/environment gets a deterministic bounded instance ID derived from validated lowercase project and environment identifiers plus a 16-character SHA-256 suffix. The ID contains normalized project/environment slugs and the hash of the original pair. Before overwriting any per-instance path, the remote installer checks a root-owned marker file containing the exact project/environment pair. If an existing ID's marker differs or is missing, installation aborts without changing files. This detects a truncated-hash collision and avoids adopting unrelated pre-existing paths. The instance owns its binary at `/opt/backup-sys/<instance-id>/backup-sys`, configuration under `/etc/backup-sys/<instance-id>/`, service and timer units named with that ID, and a backup directory under `/var/backups/backup-sys/<instance-id>`. These paths are derived and not caller-overridable, preventing instances on the same server from sharing files or units.

The effective `BACKUP_PROJECT` combines project and environment; a managed override file forces `BACKUP_PROJECT`, `BACKUP_DIR`, and `BACKUP_FREQUENCY` after the caller config file. systemd reads `EnvironmentFile=` entries in order; later entries override earlier ones.

The required caller `BACKUP_CONFIG` secret is needed only for install operations. It is a conservative systemd EnvironmentFile-compatible format: one `KEY=value` assignment per line; blank lines and full-line `#`/`;` comments are allowed. Keys must be valid environment variable names. Values are unquoted single-line text with no leading/trailing whitespace, quote characters, backslashes, CR, LF, or NUL; interior printable whitespace, `=`, `#`, and ordinary punctuation are allowed. This avoids shell evaluation and multiline/escape ambiguity while supporting common credentials. Before transfer, reject malformed lines, duplicate keys, managed keys (`BACKUP_PROJECT`, `BACKUP_DIR`, `BACKUP_FREQUENCY`), NUL/CR, and unsupported value syntax. Transfer the secret as a file with restrictive permissions; never put contents in a command argument or log. A separate managed override file is generated remotely and takes precedence.

`backup_label` names the backup set through `BACKUP_FREQUENCY`; it does not control scheduling. It must match `^[A-Za-z0-9_-]+$`; defaults are `daily` for install operations and `manual` for a one-off backup. In `backup` mode, the workflow passes the label only as `backup-sys backup --frequency <label>` for that invocation; it does not rewrite the installed config. `interval_seconds` alone controls timer cadence, is required for install operations, and must be an integer >=3600. The recurring timer uses `OnBootSec=5min` and `OnUnitActiveSec=<interval_seconds>`. Install operations always configure a recurring timer.

The units initially run as root because docker-compose mode may need Docker access; this grants host-level control and must be documented. Do not silently weaken Compose access. If a dedicated service account supports both TCP and Compose modes without changing host security, that can be a later change.

## Workflow interface

- `project` and `environment` are required; each matches `^[a-z0-9][a-z0-9-]{0,31}$`.
- `host`, `user`, and `ssh_host_fingerprint` are required; fingerprint format is `SHA256:<base64-no-padding>`.
- SSH private key is a required caller secret. `repository_token` is optional for downloading releases from a private source repository; public releases can use the caller workflow token.
- `operation` is one of `install`, `backup`, or `install-and-backup`.
- `version` (`latest` or a semantic release tag) and `architecture` (`amd64`/`arm64`) are required only for install operations.
- `backup_label` is optional. `interval_seconds` is required for install operations.
- `BACKUP_CONFIG` is required for install operations only; backup-only uses the installed configuration on its target instance.
- Binary/config/unit/data paths are derived from validated identifiers, not caller-controlled.

## SSH host verification

The runner retrieves the presented public host key with `ssh-keyscan`, computes its SHA-256 fingerprint with `ssh-keygen -lf`, compares it to the required caller fingerprint, and only then adds that key to a temporary `known_hosts` file for SSH/SCP. A mismatch aborts before secret transfer. The key and temporary files are removed at job end.

## Release changes

The existing tag-triggered publish workflow continues building amd64/arm64 Linux archives and publishing the GHCR image. It additionally creates or updates a GitHub Release for each pushed version tag and attaches both archives plus `checksums.txt`. For `latest`, the workflow queries GitHub's latest-release endpoint, which identifies the latest stable published release and excludes drafts/prereleases; fail clearly if no latest release or expected asset exists. For an exact semantic version tag, query that tag's release and fail if no published release or expected asset exists. Download only the selected release's architecture archive and checksum file, then verify the archive against the checksum from that same release. This detects accidental corruption; it relies on the repository's protected tag/release workflow for provenance and does not claim independent cryptographic authenticity unless asset signing is added later.

## Failure handling and security

Reject unsupported operation/version/architecture values, invalid identifiers, invalid interval, malformed fingerprints, and invalid config syntax before remote mutation. Use pinned GitHub Actions revisions where actions are needed. Do not echo config contents or credentials. Installation writes only instance-derived paths, sets config permissions to `0600`, validates/reloads its units, and confirms the timer state. Repeated installs update that same instance without affecting others. A one-off backup and timer-triggered backup propagate nonzero failures. If `install-and-backup` fails during its first backup, its timer intentionally remains enabled, and the workflow log states this partial result.

## Validation

Review workflow YAML structure and shell syntax; verify the caller example; build Linux amd64/arm64 binaries; exercise input validation and install/upgrade/backup/install-and-backup flows with a local fixture or mocked SSH boundary. Include checks that distinct instances get different IDs, paths, and units; marker mismatch aborts before overwrite; repeating install only changes the selected instance; invalid fingerprint prevents any secret transfer; duplicate/managed config keys are rejected; backup-only neither updates binary nor config and only overrides the frequency for that invocation; and initial backup failure leaves the recurring timer enabled. Existing Go behavior and image publishing remain intact.
