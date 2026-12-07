# Reusable Multi-Project Backup Workflow Implementation Plan

> **For agentic workers:** Execute this plan task by task and keep each change scoped to its deliverable.

**Goal:** Let consumer repositories call backup-sys from their own GitHub Actions workflow to install a recurring backup instance or run a one-off backup on a selected server.

**Architecture:** A `workflow_call` workflow runs on the caller's hosted runner, checks out its own source using the `job.workflow_repository` and `job.workflow_sha` contexts, downloads a versioned binary release, validates config and the SSH host fingerprint, then transfers files and invokes an instance-scoped remote installer. The tag publisher attaches checksummed Linux binaries to GitHub Releases while preserving existing GHCR publication.

**Tech Stack:** GitHub Actions reusable workflows, Bash, OpenSSH, GitHub CLI, systemd, Go release binaries.

**Spec:** `docs/superpowers/specs/2026-12-02-reusable-multi-project-backup-design.md`

## Global Constraints

- `project` and `environment` use `^[a-z0-9][a-z0-9-]{0,31}$`.
- `operation` is `install`, `backup`, or `install-and-backup`.
- Version selection is `latest` or an exact semantic release tag; architecture is `amd64` or `arm64`.
- `interval_seconds` is an integer of at least 3600; `backup_label` uses `^[A-Za-z0-9_-]+$`.
- SSH key fingerprint must match `SHA256:<base64-no-padding>` before secret transfer.
- Prefer a non-secret per-service profile plus protected `profile_secrets`; preserve `BACKUP_CONFIG` as a migration path.
- Instance data, binary, config, and systemd units are isolated by a deterministic project/environment ID, with marker collision detection.
- `backup` does not update binary/config; `install-and-backup` leaves its enabled timer when the immediate backup fails.
- Do not echo secrets or put them in command arguments. Config permissions are `0600`.
- Do not add or run tests unless requested; implementation uses existing release builds and documentation.

---

### Task 1: Publish downloadable release binaries

**Files:**
- Modify: `.github/workflows/publish.yml`

**Interfaces:**
- Produces GitHub Releases for `v*` tags with `backup-sys-linux-amd64.tar.gz`, `backup-sys-linux-arm64.tar.gz`, and `checksums.txt` assets.
- Preserves the existing GHCR image tags and binary workflow artifacts.

- [x] Keep existing cross-build outputs and GHCR build/push steps.
- [x] Grant `contents: write` to the release job while retaining `packages: write`.
- [x] Use the workflow's GitHub CLI token to create the tag release if absent and upload assets with overwrite behavior if already present.
- [x] Ensure release tag and assets are derived from the pushed tag and release failures fail the workflow.

### Task 2: Add reusable deploy workflow and remote installer

**Files:**
- Create: `.github/workflows/deploy.yml`
- Create: `.github/scripts/deploy-backup-sys.sh`
- Create: `.github/scripts/validate-backup-config.py`

**Interfaces:**
- Workflow inputs: `project`, `environment`, `host`, `user`, `ssh_host_fingerprint`, `operation`, `version`, `architecture`, `backup_label`, `interval_seconds`.
- Workflow secrets: `ssh_private_key`, optional `backup_config`, optional `repository_token`.
- Remote script receives only validated identifiers/options and paths to transferred files; secret contents are never command-line arguments.

- [x] Define `workflow_call` inputs and secrets, using conditional validation so `backup` needs no version, architecture, or backup config.
- [x] Check out the reusable workflow's own repository at `job.workflow_sha`.
- [x] Resolve the latest stable or exact release, download matching assets, and verify SHA-256 before remote changes.
- [x] Validate all scalar inputs and the supplied config without printing its contents.
- [x] Verify host key fingerprint with `ssh-keyscan` and `ssh-keygen` before creating the temporary `known_hosts` entry.
- [x] Transfer the release archive, installer, and config as needed with SCP over the verified host key.
- [x] Implement remote instance ID derivation, marker collision check, install/update paths, systemd oneshot service and timer, and the three operations.
- [x] Ensure backup-only runs the installed binary/config and does not mutate persistent config or binary.

### Task 3: Document consumer usage and operating constraints

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumer examples call `steven-mendoza-z/backup-sys/.github/workflows/deploy.yml@<ref>` from a job.
- Documents per-project/environment inputs and required secrets, supported operations, release version selection, config format, root/Docker permissions, and isolation paths.

- [x] Add a reusable workflow caller example with separate dev/prod calls or a matrix.
- [x] Explain configuration secret creation without committing database/object-storage credentials.
- [x] Document public repository access, optional token for private source repo, `latest` and exact tag use, fingerprint configuration, and backup-only behavior.
- [x] Keep existing manual Docker and binary usage documentation accurate.

### Task 4: Add per-service backup profiles

**Files:**
- Create: `.github/scripts/build-backup-config.py`
- Create: `examples/postgres-compose-profile.yml`
- Modify: `.github/workflows/deploy.yml`, `README.md`, reusable-workflow spec

**Interfaces:**
- `profile_path` selects one YAML profile in the caller repository.
- `profile_secrets` provides only protected credential values as UTF-8 `KEY=value` lines.
- One workflow invocation installs one service profile; there is no multi-profile selector in the binary.

- [x] Validate profile schema, database connection/Compose settings, storage, and policy.
- [x] Generate a mode-0600 runner config and validate it before deployment.
- [x] Keep the legacy complete config secret working for existing callers.
- [x] Document per-service workflow invocation and secret boundaries.

### Task 5: Report outcomes and coordinate concurrent operations

**Files:**
- Modify: `.github/workflows/deploy.yml`, `.github/scripts/deploy-backup-sys.sh`, `README.md`, reusable-workflow spec

- [x] Write an always-run summary for each service execution with UTC timestamp, destination, status, and non-secret error code.
- [x] Serialize reusable workflow deployments and coordinate systemd/manual backups with installs using a per-instance host lock.
- [x] Install a lock helper for application migrations that must not overlap a backup or another cooperating migration.
- [x] Document matrix `fail-fast: false` so a failed service does not cancel or hide sibling results.

### Final review

- [x] Inspect the complete diff for spec coverage, secret leakage paths, input interpolation, and unintended changes to existing backup behavior.
- [x] Confirm no test suites were added or run.

