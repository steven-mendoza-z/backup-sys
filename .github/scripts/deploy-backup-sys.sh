#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if [[ $EUID -ne 0 ]]; then
  echo "installer must run as root (the SSH account needs passwordless sudo)" >&2
  exit 1
fi
if [[ $# -ne 8 ]]; then
  echo "installer expects stage directory, operation, project, environment, backup label, interval, release tag, and bootstrap volume" >&2
  exit 2
fi

stage_dir=$1
extract_dir=''
timer_was_active=false
timer_paused=false
operation=$2
project=$3
environment=$4
backup_label=$5
interval_seconds=$6
release_tag=$7
bootstrap_volume=$8
identifier_re='^[a-z0-9][a-z0-9-]{0,31}$'
label_re='^[A-Za-z0-9_-]+$'
version_re='^(v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?|source-[a-f0-9]{40})$'

[[ $project =~ $identifier_re && $environment =~ $identifier_re ]] || { echo "invalid project/environment identifier" >&2; exit 2; }
[[ $backup_label =~ $label_re ]] || { echo "invalid backup label" >&2; exit 2; }
case "$operation" in
  install|install-and-backup)
    [[ $interval_seconds =~ ^[0-9]{4,10}$ ]] && (( 10#$interval_seconds >= 3600 )) || { echo "interval_seconds must be an integer >= 3600" >&2; exit 2; }
    [[ $release_tag =~ $version_re ]] || { echo "invalid release tag" >&2; exit 2; }
    ;;
  backup)
    ;;
  pre-deploy)
    [[ $bootstrap_volume =~ ^[a-z0-9][a-z0-9_-]{0,127}$ ]] || { echo "invalid bootstrap Docker volume" >&2; exit 2; }
    ;;
  *) echo "unsupported operation" >&2; exit 2 ;;
esac

instance_hash=$(printf '%s\0%s' "$project" "$environment" | sha256sum | cut -c1-16)
instance_id="${project}-${environment}-${instance_hash}"
[[ $stage_dir =~ ^/tmp/backup-sys-${instance_id}\.[A-Za-z0-9]{8}$ ]] || { echo "invalid staging directory" >&2; exit 2; }
[[ -d $stage_dir && ! -L $stage_dir ]] || { echo "staging directory is missing or unsafe" >&2; exit 1; }
cleanup() {
  if [[ -n "$extract_dir" ]]; then
    rm -rf -- "$extract_dir"
  fi
  rm -rf -- "$stage_dir"
  if [[ "$timer_paused" == true && "$timer_was_active" == true ]]; then
    systemctl start "$timer" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

install -d -o root -g root -m 0700 /run/backup-sys/locks
deploy_lock_file="/run/backup-sys/locks/${instance_id}.deploy.lock"
run_lock_file="/run/backup-sys/locks/${instance_id}.run.lock"
exec 9>"$deploy_lock_file"
flock --wait 3600 9 || { echo "timed out waiting for another deployment of this instance" >&2; exit 1; }

config_dir="/etc/backup-sys/${instance_id}"
binary_dir="/opt/backup-sys/${instance_id}"
data_dir="/var/backups/backup-sys/${instance_id}"
marker_dir="/var/lib/backup-sys/instances"
marker_file="${marker_dir}/${instance_id}.owner"
service="backup-sys-${instance_id}.service"
timer="backup-sys-${instance_id}.timer"
base_config="${config_dir}/backup.env"
managed_config="${config_dir}/managed.env"
binary="${binary_dir}/backup-sys"
expected_marker=$(printf '%s\n%s\n' "$project" "$environment")

check_paths() {
  for path in "$config_dir" "$binary_dir" "$data_dir" "$marker_file" "$marker_dir" "/etc/systemd/system/${service}" "/etc/systemd/system/${timer}"; do
    [[ ! -L $path ]] || { echo "instance path is a symlink; refusing to continue" >&2; exit 1; }
  done
}
check_marker() {
  check_paths
  if [[ -e $marker_file && ! -f $marker_file ]]; then
    echo "instance ownership marker is not a regular file; refusing to continue" >&2
    exit 1
  fi
  if [[ -f $marker_file ]]; then
    if [[ $(cat "$marker_file") != "${project}"$'\n'"${environment}" ]]; then
      echo "instance ID collision detected; existing marker does not match" >&2
      exit 1
    fi
  elif [[ -e $config_dir || -e $binary_dir || -e $data_dir || -e "/etc/systemd/system/${service}" || -e "/etc/systemd/system/${timer}" ]]; then
    echo "instance paths exist without an ownership marker; refusing to adopt them" >&2
    exit 1
  fi
}

case "$operation" in
  install|install-and-backup)
    [[ -f "${stage_dir}/backup-sys-linux.tar.gz" && -f "${stage_dir}/backup.env" && -f "${stage_dir}/backup-sys-alert" ]] || { echo "staged release/config/alert assets are missing" >&2; exit 1; }
    check_marker
    if systemctl is-active --quiet "$timer"; then
      timer_was_active=true
    fi
    systemctl stop "$timer" >/dev/null 2>&1 || true
    timer_paused=true
    waited=0
    while systemctl is-active --quiet "$service"; do
      if (( waited >= 3600 )); then
        echo "timed out waiting for the active backup to finish before installation" >&2
        exit 1
      fi
      sleep 1
      ((waited += 1))
    done
    exec 8>"$run_lock_file"
    flock --wait 3600 8 || { echo "timed out waiting for this instance's active backup to finish before installation" >&2; exit 1; }
    if [[ ! -f $marker_file ]]; then
      install -d -o root -g root -m 0700 "$marker_dir"
      marker_tmp=$(mktemp "${marker_dir}/.${instance_id}.XXXXXX")
      printf '%s' "$expected_marker" > "$marker_tmp"
      chmod 0600 "$marker_tmp"
      mv -f "$marker_tmp" "$marker_file"
    fi
    install -d -o root -g root -m 0700 "$config_dir" "$binary_dir" "$data_dir"
    chmod 0700 "$data_dir"

    helper_tmp=$(mktemp /usr/local/bin/.backup-sys-with-lock.XXXXXX)
    cat > "$helper_tmp" <<'LOCK_HELPER'
#!/usr/bin/env bash
set -Eeuo pipefail
identifier_re='^[a-z0-9][a-z0-9-]{0,31}$'
if [[ $EUID -ne 0 ]]; then
  echo "backup-sys-with-lock must run through sudo" >&2
  exit 1
fi
if [[ $# -lt 4 || ! $1 =~ $identifier_re || ! $2 =~ $identifier_re || $3 != -- ]]; then
  echo "usage: sudo backup-sys-with-lock PROJECT ENVIRONMENT -- COMMAND [ARG ...]" >&2
  exit 2
fi
project=$1
environment=$2
shift 3
instance_hash=$(printf '%s\0%s' "$project" "$environment" | sha256sum | cut -c1-16)
lock_file="/run/backup-sys/locks/${project}-${environment}-${instance_hash}.run.lock"
install -d -o root -g root -m 0700 /run/backup-sys/locks
exec /usr/bin/flock --wait 3600 "$lock_file" "$@"
LOCK_HELPER
    chmod 0755 "$helper_tmp"
    chown root:root "$helper_tmp"
    mv -f "$helper_tmp" /usr/local/bin/backup-sys-with-lock

    mapfile -t archive_entries < <(tar -tzf "${stage_dir}/backup-sys-linux.tar.gz")
    if [[ ${#archive_entries[@]} -ne 1 || ${archive_entries[0]} != "backup-sys" ]]; then
      echo "release archive must contain only the backup-sys executable" >&2
      exit 1
    fi
    extract_dir=$(mktemp -d "/tmp/backup-sys-extract-${instance_id}.XXXXXX")
    tar -xzf "${stage_dir}/backup-sys-linux.tar.gz" -C "$extract_dir"
    [[ -f "${extract_dir}/backup-sys" && ! -L "${extract_dir}/backup-sys" ]] || { echo "release executable is missing or invalid" >&2; exit 1; }
    install -o root -g root -m 0755 "${extract_dir}/backup-sys" "${binary}.new"
    mv -f "${binary}.new" "$binary"
    install -o root -g root -m 0600 "${stage_dir}/backup.env" "${base_config}.new"
    mv -f "${base_config}.new" "$base_config"

    managed_tmp=$(mktemp "${config_dir}/.managed.XXXXXX")
    {
      printf 'BACKUP_PROJECT=%s-%s\n' "$project" "$environment"
      printf 'BACKUP_DIR=%s\n' "$data_dir"
      printf 'BACKUP_FREQUENCY=%s\n' "$backup_label"
      printf 'BACKUP_LOCK_FILE=%s\n' "$run_lock_file"
    } > "$managed_tmp"
    chmod 0600 "$managed_tmp"
    mv -f "$managed_tmp" "$managed_config"

    install -d -o root -g root -m 0755 /usr/local/libexec
    install -o root -g root -m 0755 "${stage_dir}/backup-sys-alert" /usr/local/libexec/backup-sys-alert
    if [[ -f "${stage_dir}/alert.env" ]]; then
      install -o root -g root -m 0600 "${stage_dir}/alert.env" "${config_dir}/alert.env.new"
      mv -f "${config_dir}/alert.env.new" "${config_dir}/alert.env"
      on_failure="OnFailure=backup-sys-alert@${instance_id}.service"
    else
      rm -f "${config_dir}/alert.env"
      on_failure=''
    fi

    service_tmp=$(mktemp "/etc/systemd/system/.${service}.XXXXXX")
    cat > "$service_tmp" <<UNIT
[Unit]
Description=PostgreSQL backup for ${project}/${environment}
After=network-online.target
Wants=network-online.target
${on_failure}

[Service]
Type=oneshot
EnvironmentFile=${base_config}
EnvironmentFile=${managed_config}
ExecStartPre=/usr/bin/install -d -o root -g root -m 0700 /run/backup-sys/locks
ExecStart=${binary} backup --frequency ${backup_label}
UNIT
    chmod 0644 "$service_tmp"
    mv -f "$service_tmp" "/etc/systemd/system/${service}"

    timer_tmp=$(mktemp "/etc/systemd/system/.${timer}.XXXXXX")
    cat > "$timer_tmp" <<UNIT
[Unit]
Description=Scheduled PostgreSQL backup for ${project}/${environment}
${on_failure}

[Timer]
OnActiveSec=5min
OnUnitActiveSec=${interval_seconds}s
Unit=${service}
Persistent=true

[Install]
WantedBy=timers.target
UNIT
    chmod 0644 "$timer_tmp"
    mv -f "$timer_tmp" "/etc/systemd/system/${timer}"
    if [[ -n "$on_failure" ]]; then
      alert_unit_tmp=$(mktemp "/etc/systemd/system/.backup-sys-alert@.service.XXXXXX")
      cat > "$alert_unit_tmp" <<'UNIT'
[Unit]
Description=Notify about a failed backup-sys unit (%i)

[Service]
Type=oneshot
ExecStart=/usr/local/libexec/backup-sys-alert %i
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
UNIT
      chmod 0644 "$alert_unit_tmp"
      mv -f "$alert_unit_tmp" /etc/systemd/system/backup-sys-alert@.service
    fi
    systemctl daemon-reload
    systemctl enable --now "$timer"
    systemctl restart "$timer"
    systemctl is-enabled --quiet "$timer"
    systemctl is-active --quiet "$timer"
    timer_paused=false
    echo "Installed backup-sys instance ${instance_id} (release ${release_tag}); timer is active."
    if [[ $operation == install-and-backup ]]; then
      flock --unlock 8
      if ! systemctl start --wait "$service"; then
        echo "Initial backup failed; the recurring timer remains enabled for its next run." >&2
        exit 1
      fi
      echo "Initial backup completed for ${instance_id}."
    else
      flock --unlock 8
    fi
    ;;
  backup|pre-deploy)
    check_marker
    if [[ ! -f $base_config || ! -f $managed_config || ! -x $binary ]]; then
      if [[ $operation == pre-deploy ]]; then
        if ! existing_volumes=$(docker volume ls --format '{{.Name}}' --filter "name=${bootstrap_volume}"); then
          echo "could not query Docker volumes; refusing to skip the pre-deploy backup" >&2
          exit 1
        fi
        volume_exists=false
        while IFS= read -r volume; do
          if [[ $volume == "$bootstrap_volume" ]]; then
            volume_exists=true
            break
          fi
        done <<< "$existing_volumes"
        if [[ $volume_exists == false ]]; then
          echo "Initial deployment: database volume does not exist; pre-deploy backup is not required."
          exit 0
        fi
      fi
      echo "backup-sys instance is not installed or its configuration is incomplete" >&2
      exit 1
    fi
    run_dir="/run/backup-sys/${instance_id}"
    install -d -o root -g root -m 0700 "$run_dir"
    runtime_env=$(mktemp "${run_dir}/manual.XXXXXX.env")
    trap 'rm -f -- "$runtime_env" "$stage_dir"' EXIT
    cat "$base_config" "$managed_config" > "$runtime_env"
    printf 'BACKUP_FREQUENCY=%s\n' "$backup_label" >> "$runtime_env"
    chmod 0600 "$runtime_env"
    systemd-run --quiet --wait --pipe --collect \
      --unit="backup-sys-once-${instance_id}-$$" \
      --property="EnvironmentFile=${runtime_env}" \
      "$binary" backup --frequency "$backup_label"
    echo "One-off ${operation} backup completed for ${instance_id}."
    ;;
esac
