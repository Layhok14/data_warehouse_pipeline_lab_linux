#!/usr/bin/env bash
# Applies the password policy to the shared PostgreSQL server, or removes it.
# Usage:
#   ./database/password_policy/apply.sh [--compose-file PATH] [--remove] [--yes]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="${POSTGRES_STACK_DIR:-$HOME/DataEngineering/postgres-cluster}/compose.yaml"
PROJECT="dlp-postgres"
CONTAINER="dlp-postgres-primary"
IMAGE="dlp-postgres:17"
REMOVE=0
YES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --project) PROJECT="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --remove) REMOVE=1; shift ;;
    -y|--yes) YES=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

OVERLAY="$SCRIPT_DIR/compose.policy.yaml"
BACKUPS_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)/backups"
STACK_DIR="$(dirname "$COMPOSE_FILE")"
STACK_ENV="$STACK_DIR/.env"

stop_err() { echo -e "\033[0;31mSTOPPED: $1\033[0m" >&2; exit 1; }
invoke_sql() { docker exec -e PGPASSWORD "$CONTAINER" psql -U postgres -w -At -v ON_ERROR_STOP=1 -c "$1"; }

wait_ready() {
  for _ in $(seq 1 30); do
    if docker exec "$CONTAINER" pg_isready -U postgres -q 2>/dev/null; then
      return 0
    fi
    sleep 2
  done
  return 1
}

get_volume() {
  docker inspect "$CONTAINER" --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}'
}

[[ -f "$COMPOSE_FILE" ]] || stop_err "Compose file not found: $COMPOSE_FILE"

CLUSTER=0
PRIMARY_VOLUME="${PROJECT}_postgres_data"
if [[ -f "$STACK_ENV" ]]; then
  if grep -qE '^COMPOSE_FILE=.*compose\.cluster\.yaml' "$STACK_ENV"; then
    CLUSTER=1
  fi
  pv=$(grep -E '^PRIMARY_VOLUME=' "$STACK_ENV" | head -n1 | cut -d= -f2- || true)
  [[ -n "$pv" ]] && PRIMARY_VOLUME="$pv"
fi

CLUSTER_ARGS=()
if [[ "$CLUSTER" -eq 1 ]]; then
  CLUSTER_ARGS=(-f "$SCRIPT_DIR/../cluster/compose.cluster.yaml")
fi

start_original() {
  if [[ "$CLUSTER" -eq 1 ]]; then
    docker compose --project-directory "$STACK_DIR" -p "$PROJECT" -f "$COMPOSE_FILE" -f "$OVERLAY" "${CLUSTER_ARGS[@]}" up -d
  else
    docker compose --project-directory "$STACK_DIR" -p "$PROJECT" -f "$COMPOSE_FILE" up -d
  fi
}

VOLUME="$(get_volume)"
[[ "$VOLUME" == "$PRIMARY_VOLUME" ]] || stop_err "Container uses volume '$VOLUME', expected '$PRIMARY_VOLUME'."
if [[ "$REMOVE" -eq 1 && "$CLUSTER" -eq 1 ]]; then
  stop_err "The cluster uses the policy image. The policy cannot be removed while compose.cluster.yaml is loaded."
fi

if ! docker exec -e PGPASSWORD "${CONTAINER}" psql -U postgres -w -Atc 'SELECT 1' >/dev/null 2>&1; then
  read -rsp "Password for the postgres administrator on $CONTAINER: " PGPASSWORD
  echo
  export PGPASSWORD
  docker exec -e PGPASSWORD "${CONTAINER}" psql -U postgres -w -Atc 'SELECT 1' >/dev/null 2>&1 \
    || stop_err "Cannot sign in to $CONTAINER as postgres. Nothing changed."
fi

DATABASES="$(invoke_sql 'SELECT count(*) FROM pg_database')"

if [[ "$YES" -ne 1 ]]; then
  echo "This restarts $CONTAINER and disconnects every application using it."
  read -rp "Type APPLY to continue: " confirm
  [[ "$confirm" == "APPLY" ]] || stop_err "Cancelled. Nothing changed."
fi

if [[ "$REMOVE" -eq 1 ]]; then
  start_original
  wait_ready || stop_err "Server did not start. Check: docker logs $CONTAINER"
  [[ -z "$(invoke_sql 'SHOW shared_preload_libraries')" ]] || stop_err "The policy is still loaded. Remove its options from $COMPOSE_FILE."
  echo -e "\033[0;32mPolicy removed. Passwords and data are unchanged.\033[0m"
  exit 0
fi

mkdir -p "$BACKUPS_DIR"
DUMP="$BACKUPS_DIR/${CONTAINER}_all_$(date +%Y%m%d_%H%M%S).sql"
docker exec -e PGPASSWORD "$CONTAINER" pg_dumpall -U postgres -w -f /tmp/policy_backup.sql \
  || stop_err "Backup failed. Nothing changed."
docker cp "${CONTAINER}:/tmp/policy_backup.sql" "$DUMP" || stop_err "Backup copy failed."
docker exec "$CONTAINER" rm -f /tmp/policy_backup.sql
grep -q 'PostgreSQL database cluster dump complete' "$DUMP" || stop_err "Backup is incomplete. Nothing changed."
echo "Backup: $DUMP"

docker build -q -t "$IMAGE" "$SCRIPT_DIR" || stop_err "Image build failed. Nothing changed."

if ! docker compose --project-directory "$STACK_DIR" -p "$PROJECT" -f "$COMPOSE_FILE" -f "$OVERLAY" "${CLUSTER_ARGS[@]}" up -d \
  || ! wait_ready \
  || [[ "$(get_volume)" != "$VOLUME" ]] \
  || [[ "$(invoke_sql 'SELECT count(*) FROM pg_database')" != "$DATABASES" ]] \
  || ! docker exec -i -e PGPASSWORD "$CONTAINER" psql -q -U postgres -w -v ON_ERROR_STOP=1 < "$SCRIPT_DIR/password_policy.sql" \
  || [[ "$(invoke_sql 'SHOW credcheck.password_min_length')" != "14" ]]; then
  echo -e "\033[0;33mVerification failed. Restoring the original server.\033[0m"
  start_original
  if wait_ready; then
    stop_err "Original server restored."
  fi
  stop_err "Original server did not start. Check: docker logs $CONTAINER"
fi

echo -e "\033[0;32mPassword policy is active.\033[0m"
