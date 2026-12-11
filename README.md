# backup-sys

Reusable PostgreSQL backup and restore runner distributed as Linux binaries and an optional Docker image. It supports direct TCP connections or execution inside a PostgreSQL Docker Compose service.

The runner is implemented in Go. The image uses a multi-stage build and includes only the compiled runner, PostgreSQL client tools, and CA certificates at runtime.

## Release

Push a tag such as `v1.0.0`. GitHub Actions publishes the optional Docker image `ghcr.io/steven-mendoza-z/backup-sys:1.0.0` plus `:latest`, and publishes Linux amd64/arm64 binaries with SHA-256 checksums as both GitHub Release assets and workflow artifacts. Configure the GHCR package as public, or grant pull access to each consuming server.

Build the image locally with `docker build -t backup-sys:local .`.
## Call from another repository

`backup-sys` exposes a reusable GitHub Actions workflow. The calling project owns the deployment workflow and decides when to call it; this repository only publishes releases and does not deploy itself. Each call targets one server and one project/environment instance, so a single consumer can create separate `dev` and `prod` jobs or call the workflow from several repositories.

The target host must be Linux with systemd and SSH on port 22. The SSH account must have passwordless `sudo` access because the installer creates system units and protected configuration under `/etc`, `/opt`, `/var/lib`, and `/var/backups`. In `docker-compose` mode, the scheduled service runs as root and can control the Docker daemon; in `tcp` mode, install the PostgreSQL client tools (`pg_dump`, `dropdb`, `createdb`, and `pg_restore`) on the host.

For each service, commit a non-secret YAML profile to the caller repository and store its credentials as protected GitHub Environment secrets. Configure an Actions environment whose name matches `environment` (for example, `prod`) in the consuming repository, or set `github_environment` to a service-specific environment name (for example, `iam-prod`). The reusable workflow binds its deployment job to that environment, so its approvals and protected secrets apply before deployment. It checks out the caller commit, validates the profile, combines it with `profile_secrets`, then sends the generated config to the host with restrictive permissions. Passwords, storage keys, tokens, and other credentials must not be committed in the profile. The older complete `backup_config` secret remains supported for migration, but new integrations should use profiles.

The SSH private key and profile secrets should be protected GitHub Actions secrets. The SSH key may be an unencrypted OpenSSH/PEM private key or Base64-encoded text of that key; encrypted keys are not supported. The fingerprint should be a repository or environment variable containing the expected SHA-256 host key fingerprint, obtained from a trusted source. For example, on the server:

```sh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub -E sha256
```

`profile_secrets` uses UTF-8 `KEY=value` lines, for example `BACKUP_DB_APP_PASSWORD=...` and storage credentials. Values must be single-line, unquoted, and have no leading/trailing whitespace, quote characters, backslashes, CR, or NUL. The profile builder accepts only credential keys required by the selected service profile. Define `profile_secrets` (and optionally `ssh_private_key`) as secrets on the matching GitHub Environment; the workflow's environment protection gate runs before these secrets are used. Alternatively, map secrets explicitly in the caller job. The legacy `backup_config` secret uses the same line format and must not include `BACKUP_PROJECT`, `BACKUP_DIR`, `BACKUP_FREQUENCY`, or `BACKUP_LOCK_FILE`; the workflow manages those values per instance.

Example non-secret service profile (see [`examples/postgres-compose-profile.yml`](examples/postgres-compose-profile.yml)):

```yaml
version: 1
service_id: inventory-api
database:
  engine: postgresql
  mode: docker-compose
  compose:
    directory: /srv/inventory-api/current
    file: docker-compose.production.yml
    env_file: /etc/inventory-api/compose.env
  databases:
    - alias: app
      name: inventory
      user: inventory
      service: postgres
      password_env: POSTGRES_PASSWORD
storage:
  provider: r2
  bucket: company-backups
  prefix: inventory/prod
  region: auto
  endpoint_url: https://account-id.r2.cloudflarestorage.com
policy:
  frequency: daily
  interval_seconds: 86400
  local_retention_count: 3
```

`engine` currently supports `postgresql`; `mode` is `tcp` or `docker-compose`. For TCP, each database declares `host` and optional `port`, while its `BACKUP_DB_<ALIAS>_PASSWORD` comes from `profile_secrets`. Compose mode uses each database's Compose `service` and `password_env`. `storage.provider` can be empty for local-only backups, `s3`, `r2`, or `gcs`. S3/R2 credentials come from `profile_secrets` (`AWS_SESSION_TOKEN` is optional); their `region` is optional. GCS uses Application Default Credentials available to the host. Each workflow invocation deploys one profile to one project/environment instance. Invoke the reusable workflow once for each service; use separate `project`/`environment` pairs when services need independent instances on the same host.

Example caller workflow deploying a service profile (invoke the reusable workflow once per service profile):

```yaml
name: Configure database backups

on:
  workflow_dispatch:

jobs:
  install-inventory-prod:
    uses: steven-mendoza-z/backup-sys/.github/workflows/deploy.yml@main
    with:
      project: inventory
      environment: prod
      host: ${{ vars.BACKUP_HOST }}
      user: ${{ vars.BACKUP_SSH_USER }}
      ssh_host_fingerprint: ${{ vars.BACKUP_SSH_FINGERPRINT }}
      profile_path: backup/profiles/inventory-api.yml
      operation: install-and-backup
      version: v1.2.3
      architecture: amd64
    secrets:
      ssh_private_key: ${{ secrets.BACKUP_SSH_KEY }}
```

Call this job again with a different `profile_path`, `project`/`environment`, or target host for another service or environment. The profile's `frequency` and `interval_seconds` define defaults; the optional workflow inputs `backup_label` and `interval_seconds` override them for that installation.

For several independent services, call the reusable workflow from a matrix with `strategy.fail-fast: false`. Give each service a unique `project`, profile, and (if its credentials differ) `github_environment`, where that environment contains its own `profile_secrets`. Each matrix job writes its own result to the GitHub job summary with service, environment, UTC timestamp, destination host/instance, result, and a non-secret error code. A failing service marks the overall matrix job failed, while the other services continue and keep their individual results visible.

```yaml
jobs:
  backup-services:
    strategy:
      fail-fast: false
      matrix:
        include:
          - project: purpleblue-iam
            profile: backup/profiles/iam.yml
            github_environment: iam-prod
          - project: purpleblue-erp
            profile: backup/profiles/erp.yml
            github_environment: erp-prod
    uses: steven-mendoza-z/backup-sys/.github/workflows/deploy.yml@main
    with:
      project: ${{ matrix.project }}
      environment: prod
      github_environment: ${{ matrix.github_environment }}
      host: ${{ vars.BACKUP_HOST }}
      user: ${{ vars.BACKUP_SSH_USER }}
      ssh_host_fingerprint: ${{ vars.BACKUP_SSH_FINGERPRINT }}
      profile_path: ${{ matrix.profile }}
      operation: install-and-backup
      version: v1.2.3
      architecture: amd64
    secrets:
      ssh_private_key: ${{ secrets.BACKUP_SSH_KEY }}
```

For production, pin the reusable workflow reference to a reviewed commit SHA instead of a moving branch. Set `version: source` to build and install the exact commit that provides the pinned reusable workflow; alternatively, use `latest` or a semantic release tag such as `v1.2.3` to install a published binary whose checksum is verified before transfer. `architecture` supports `amd64` and `arm64`. An optional `alert_webhook_url` secret installs a systemd failure notifier; the webhook is never included in notification text or logs.

Operations:

- `install` installs or updates the selected instance and enables its recurring timer without running a backup immediately.
- `install-and-backup` does the same, then runs an initial backup. If that backup fails, the workflow fails but leaves the recurring timer enabled.
- `backup` runs a one-off backup using the instance's currently installed binary and configuration. It does not install a version or change the saved configuration. Omit `version`, `architecture`, `interval_seconds`, `profile_path`, `profile_secrets`, and `backup_config`; the default backup label is `manual`.
- `pre-deploy` runs a one-off backup using the installed instance. For a first deployment, pass `bootstrap_volume`; it succeeds without a backup only when the instance is not installed and that Docker volume does not exist. If the volume exists but backup-sys is absent or misconfigured, it fails closed.

The timer waits five minutes after activation (or reboot) and then uses `interval_seconds` (minimum `3600`) between runs. `backup_label` only names the backup set; it does not set the timer interval. Instance binaries, configuration, systemd units, and local backup data use paths derived from project and environment, so installs for different environments on the same host do not overwrite each other. A fingerprint mismatch aborts before any config or binary is transferred. If the source repository is private, pass `repository_token` with read access to its contents/releases. For Compose mode, set `BACKUP_COMPOSE_DIRECTORY` to the absolute server-side directory containing the Compose file; systemd services do not inherit a deployment shell working directory.

The reusable workflow serializes deployments by project/environment. On the server, a per-instance deploy lock serializes workflow operations. The binary itself takes a shared per-instance run lock for every `backup`, scheduled backup, and `restore`, so direct invocations also serialize with the timer and with migrations. Configuration/binary updates take the same lock while installing. Operations wait up to one hour for each lock before failing with a clear lock timeout. To serialize platform database migrations with backups and with other deployments, run migration commands through the installed lock helper:

```sh
sudo /usr/local/bin/backup-sys-with-lock purpleblue-iam prod -- ./scripts/migrate-database.sh
```

Every workflow that touches the same database must use the same `project` and `environment` pair when invoking the helper. This holds the lock for the full migration command and prevents the backup binary or another cooperating deployment on the same host from entering the critical section concurrently. Direct `backup-sys backup` and `backup-sys restore` invocations acquire the configured `BACKUP_LOCK_FILE`; no additional wrapper is needed for those commands. The lock is host-local; deployments against one database through different hosts require a shared/distributed lock.

## Run on a VM with Compose PostgreSQL

For projects whose PostgreSQL server already runs in Compose, run the Linux binary on the VM with `BACKUP_EXECUTION_MODE=docker-compose`. The runner uses `docker compose exec` to execute `pg_dump`, `dropdb`, `createdb`, and `pg_restore` inside the configured database service. PostgreSQL client tools do not need to be installed on the VM, and no backup container or Docker socket mount is needed.

Example environment for one database:

```dotenv
BACKUP_EXECUTION_MODE=docker-compose
BACKUP_PROJECT=inventory
BACKUP_DATABASES=app
BACKUP_DB_APP_SERVICE=postgres
BACKUP_DB_APP_NAME=inventory
BACKUP_DB_APP_USER=inventory
BACKUP_DB_APP_PASSWORD_ENV=POSTGRES_PASSWORD
BACKUP_DIR=/var/backups/inventory
BACKUP_STORAGE_PROVIDER=r2
BACKUP_STORAGE_BUCKET=company-backups
BACKUP_STORAGE_PREFIX=inventory/prod
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
AWS_ACCESS_KEY_ID=<access-key>
AWS_SECRET_ACCESS_KEY=<secret-key>
BACKUP_COMPOSE_DIRECTORY=/opt/inventory
BACKUP_COMPOSE_FILE=docker-compose.yml
```

`BACKUP_COMPOSE_DIRECTORY` defaults to the current directory and `BACKUP_COMPOSE_FILE` defaults to `docker-compose.yml`. Set `BACKUP_COMPOSE_ENV_FILE` if Compose needs a non-default interpolation env file. The matching `_SERVICE` value is the Compose service name, not `container_name`. In Compose mode, `_HOST` is optional; the client tools use the local PostgreSQL socket inside that service.

The configured environment variable (default `POSTGRES_PASSWORD`) must be present in the database service. Compose mode does not need the database password in the VM environment. The VM account running the binary needs Docker Compose access; Docker daemon access grants host-level control, so use a dedicated trusted deployment account. Do not mount `/var/run/docker.sock` into the backup-sys image. Schedule `backup-sys backup --frequency daily` from cron/systemd, or run `backup-sys schedule` as a service.

After downloading and extracting the Linux binary artifact from its tagged workflow run, install it with:

```sh
tar -xzf backup-sys-linux-amd64.tar.gz
sudo install -m 0755 backup-sys /usr/local/bin/backup-sys
```

Use `backup-sys-linux-arm64.tar.gz` on ARM64 VMs.

## TCP mode

The default `BACKUP_EXECUTION_MODE=tcp` connects to PostgreSQL over TCP and requires `pg_dump`, `dropdb`, `createdb`, and `pg_restore` on the same host. Use PostgreSQL client tools version 13 or newer because restore uses `dropdb --force`. The `pg_dump` major version must be at least the server's major version; PostgreSQL refuses dumps from a newer server using an older `pg_dump`. Use this mode in the Docker image or when PostgreSQL tools are already installed on the VM.

## Configuration

Set `BACKUP_DATABASES` to comma-separated database aliases. In TCP mode, set `BACKUP_DB_<ALIAS>_HOST`, `PORT`, `NAME`, `USER`, and `PASSWORD`. In Compose mode, set `SERVICE`, `NAME`, and `USER`; `_PASSWORD_ENV` defaults to `POSTGRES_PASSWORD` and identifies the password variable inside the database container. Aliases are case-insensitive and may contain letters, digits, `_`, and `-`.

Storage settings: `BACKUP_STORAGE_PROVIDER` (`s3`, `r2`, `gcs`, or empty for local only), `BACKUP_STORAGE_BUCKET`, optional `BACKUP_STORAGE_PREFIX`, and `BACKUP_DIR` (default `/backups`). S3/R2 use `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; R2 also requires the account S3 endpoint in `R2_ENDPOINT_URL`. GCS uses Application Default Credentials.

The default command schedules an immediate backup and then repeats at `BACKUP_INTERVAL_SECONDS`. Set `BACKUP_RUN_ON_START=false` to skip the initial scheduled run. One-off commands:

```sh
docker run --rm --env-file .env -v postgres_backups:/backups ghcr.io/steven-mendoza-z/backup-sys:1.0.0 backup --frequency manual
docker run --rm --env-file .env -v postgres_backups:/backups ghcr.io/steven-mendoza-z/backup-sys:1.0.0 restore --frequency manual --timestamp 20261020T120000Z
docker run --rm --env-file .env -v postgres_backups:/backups ghcr.io/steven-mendoza-z/backup-sys:1.0.0 restore --frequency pre-deploy --backup-name inventory-app-20261020T120000Z.dump --database app
```

Restore replaces the selected target database. Select a known set by timestamp or dump filename, or choose the newest complete set for the requested frequency:

```sh
backup-sys restore --frequency pre-deploy --timestamp 20261020T120000Z
backup-sys restore --frequency pre-deploy --backup-name inventory-app-20261020T120000Z.dump --database app
backup-sys restore --frequency pre-deploy --latest
backup-sys restore --frequency daily --latest --database app
```

Exactly one of `--timestamp`, `--backup-name`, or `--latest` is required. A backup filename must be the basename in the format `<project>-<database>-<timestamp>.dump` generated by backup-sys, with no path. Its project and database alias are validated against the configuration and selected databases. The extracted timestamp selects that backup set; without `--database`, it restores all configured databases from the same timestamp, while `--database` can restrict the restore. `--latest` chooses the newest timestamp complete for the selected databases, combining local and remote objects. Remote latest discovery requires list permission under the project's backup prefix as well as download permission. If a backup set is incomplete, latest skips it and chooses the next newest complete set; it fails without restoring anything when no complete set exists. Dumps use PostgreSQL custom format; local retention defaults to three backup sets per database and frequency. Remote object retention is managed by the bucket's lifecycle policy.

## Docker Compose

Give the service network access to the configured database hosts and mount persistent storage at `/backups`:

```yaml
services:
  postgres-backup:
    image: ghcr.io/steven-mendoza-z/backup-sys:1.0.0
    environment:
      BACKUP_PROJECT: inventory
      BACKUP_DATABASES: app
      BACKUP_DB_APP_HOST: postgres
      BACKUP_DB_APP_PORT: 5432
      BACKUP_DB_APP_NAME: inventory
      BACKUP_DB_APP_USER: ${POSTGRES_USER}
      BACKUP_DB_APP_PASSWORD: ${POSTGRES_PASSWORD}
      BACKUP_STORAGE_PROVIDER: r2
      BACKUP_STORAGE_BUCKET: company-backups
      BACKUP_STORAGE_PREFIX: inventory/prod
      R2_ENDPOINT_URL: ${R2_ENDPOINT_URL}
      AWS_ACCESS_KEY_ID: ${AWS_ACCESS_KEY_ID}
      AWS_SECRET_ACCESS_KEY: ${AWS_SECRET_ACCESS_KEY}
    volumes:
      - postgres_backups:/backups
    restart: unless-stopped
```

Keep credentials in a secrets manager or protected deployment environment. Grant the storage identity only required object access and periodically verify restores in a non-production environment.
