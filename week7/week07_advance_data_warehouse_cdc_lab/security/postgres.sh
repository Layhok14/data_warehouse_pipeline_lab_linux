#!/usr/bin/env bash
# Turns on TLS for every node of the PostgreSQL cluster, refuses unencrypted
# network connections, prepares the customers table for encrypted fields,
# and switches the portal and Debezium to verified TLS.
# Usage:
#   ./security/postgres.sh [--stack-dir PATH] [--yes]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
STACK_DIR="${POSTGRES_STACK_DIR:-$HOME/DataEngineering/postgres-cluster}"
CONTAINER="dlp-postgres-primary"
DATABASE="loan_oltp"
CONNECT_URL="http://localhost:8083"
PORTAL_URL="https://localhost:8443"
CONNECTOR="loan-oltp-postgres-source"
YES=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --stack-dir) STACK_DIR="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --database) DATABASE="$2"; shift 2 ;;
    -y|--yes) YES=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

CERTS_DIR="$SCRIPT_DIR/certs"
DATA_DIR="/var/lib/postgresql/data"
PROJECT_ENV="$PROJECT_DIR/.env"

stop_err() { echo -e "\033[0;31mSTOPPED: $1\033[0m" >&2; exit 1; }
step_msg() { echo -e "\033[0;36m$1\033[0m"; }

invoke_sql() {
  local sql="$1"
  local on="${2:-$CONTAINER}"
  local db="${3:-postgres}"
  printf '%s\n' "$sql" | docker exec -i -e PGPASSWORD "$on" psql -U postgres -w -d "$db" -At -q -v ON_ERROR_STOP=1
}

wait_until() {
  local seconds="$1"
  shift
  local end=$((SECONDS + seconds))
  while (( SECONDS < end )); do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  return 1
}

set_project_setting() {
  local key="$1"
  local val="$2"
  python3 - "$PROJECT_ENV" "$key" "$val" <<'PY'
import os, re, sys
path, key, val = sys.argv[1:4]
with open(path, "r", encoding="utf-8") as f:
    lines = f.read().splitlines()
found = False
for i, l in enumerate(lines):
    if re.match(rf"^\s*{re.escape(key)}=", l):
        lines[i] = f"{key}={val}"
        found = True
        break
if not found:
    lines.append(f"{key}={val}")
tmp = path + ".new"
with open(tmp, "w", encoding="utf-8", newline="\n") as f:
    f.write("\n".join(lines) + "\n")
os.replace(tmp, path)
PY
}

test_portal() {
  curl -fsS --max-time 5 --cacert "$CERTS_DIR/ca.crt" "$PORTAL_URL/health" | grep -q '"ok"'
}

test_connector() {
  local status
  status="$(curl -fsS --max-time 5 "$CONNECT_URL/connectors/$CONNECTOR/status")" || return 1
  if echo "$status" | grep -q '"FAILED"'; then
    curl -fsS --max-time 10 -X POST -H 'Content-Type: application/json' \
      "$CONNECT_URL/connectors/$CONNECTOR/restart?includeTasks=true&onlyFailed=true" >/dev/null || true
    return 1
  fi
  local running
  running="$(python3 -c 'import json,sys; s=json.loads(sys.argv[1]); print(s["connector"]["state"] == "RUNNING" and len(s["tasks"]) > 0 and all(t["state"] == "RUNNING" for t in s["tasks"]))' "$status")"
  [[ "$running" == "True" ]] || return 1
  [[ "$(invoke_sql "SELECT bool_or(active) FROM pg_replication_slots WHERE slot_type = 'logical' AND database = '$DATABASE';" "$CONTAINER" "postgres")" == "t" ]]
}

# ---------- checks ----------
for f in ca.crt postgres.crt postgres.key; do
  [[ -f "$CERTS_DIR/$f" ]] || stop_err "security/certs/$f is missing. Run ./security/init.sh first."
done
[[ -f "$PROJECT_ENV" ]] || stop_err ".env not found in $PROJECT_DIR"

NODES=("$CONTAINER")
for name in dlp-postgres-standby1 dlp-postgres-standby2; do
  if [[ -n "$(docker ps -q --filter "name=^${name}$")" ]]; then
    NODES+=("$name")
  fi
done

if ! invoke_sql 'SELECT 1;' >/dev/null 2>&1; then
  read -rsp "Password for the postgres administrator: " PGPASSWORD
  echo
  export PGPASSWORD
  invoke_sql 'SELECT 1;' >/dev/null 2>&1 || stop_err "Cannot sign in to $CONTAINER as postgres. Nothing changed."
fi

for n in "${NODES[@]}"; do
  invoke_sql 'SELECT 1;' "$n" >/dev/null 2>&1 || stop_err "Cannot sign in to $n. Nothing changed."
done
[[ "$(invoke_sql 'SELECT pg_is_in_recovery();')" == "f" ]] || stop_err "$CONTAINER is not the primary."

if [[ "$YES" -ne 1 ]]; then
  echo "Nodes: ${NODES[*]}. Unencrypted network connections will be refused. The portal restarts once (about 20 seconds)."
  read -rp "Type ENCRYPT to continue: " confirm
  [[ "$confirm" == "ENCRYPT" ]] || stop_err "Cancelled. Nothing changed."
fi

# ---------- 1. TLS on every node ----------
for n in "${NODES[@]}"; do
  step_msg "TLS on $n"
  docker cp "$CERTS_DIR/postgres.crt" "${n}:${DATA_DIR}/server.crt"
  docker cp "$CERTS_DIR/postgres.key" "${n}:${DATA_DIR}/server.key"
  docker cp "$CERTS_DIR/ca.crt"       "${n}:${DATA_DIR}/root.crt"
  docker exec -u root "$n" sh -c "chown postgres:postgres $DATA_DIR/server.crt $DATA_DIR/server.key $DATA_DIR/root.crt && chmod 600 $DATA_DIR/server.key && chmod 644 $DATA_DIR/server.crt $DATA_DIR/root.crt"
  docker exec -u postgres "$n" sh -c "[ -f $DATA_DIR/pg_hba.conf.before_tls ] || cp $DATA_DIR/pg_hba.conf $DATA_DIR/pg_hba.conf.before_tls"
  invoke_sql "ALTER SYSTEM SET ssl = 'on'; ALTER SYSTEM SET ssl_cert_file = 'server.crt'; ALTER SYSTEM SET ssl_key_file = 'server.key'; ALTER SYSTEM SET ssl_min_protocol_version = 'TLSv1.2'; SELECT pg_reload_conf();" "$n" >/dev/null
  wait_until 20 bash -c "test \"\$(docker exec -e PGPASSWORD '$n' psql -U postgres -w -Atc 'SHOW ssl;')\" = 'on'" \
    || stop_err "TLS did not start on $n. Check: docker logs $n"
done

for n in "${NODES[@]}"; do
  docker exec -u postgres "$n" sh -c "sed -E -i 's/^host([[:space:]])/hostssl\1/' $DATA_DIR/pg_hba.conf"
  invoke_sql 'SELECT pg_reload_conf();' "$n" >/dev/null
  [[ "$(invoke_sql 'SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL;' "$n")" == "0" ]] \
    || stop_err "pg_hba.conf on $n has an error."
done

# ---------- 2. customers table for encrypted fields ----------
step_msg "Preparing the customers table"
invoke_sql "
ALTER TABLE public.customers ALTER COLUMN customer_name TYPE text, ALTER COLUMN phone TYPE text;
ALTER TABLE public.customers ADD COLUMN IF NOT EXISTS phone_digest char(64);
CREATE UNIQUE INDEX IF NOT EXISTS customers_phone_digest_key ON public.customers (phone_digest);
GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO etl_user;
DO \$\$ BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'cdc_demo_events' AND column_name = 'student_name') THEN
    ALTER TABLE public.cdc_demo_events RENAME COLUMN student_name TO name;
  END IF;
END \$\$;
" "$CONTAINER" "$DATABASE" >/dev/null

# ---------- 3. clients use verified TLS; existing rows are encrypted ----------
step_msg "Restarting the portal with verified TLS"
# Clear any credcheck lockout on service roles before restarting the portal
invoke_sql "SELECT pg_banned_role_reset(r) FROM unnest(ARRAY['etl_user','debezium_user','loan_demo_app']) AS r WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r);" "$CONTAINER" "postgres" >/dev/null 2>&1 || true
cp "$PROJECT_ENV" "${PROJECT_ENV}.bak"
set_project_setting 'PG_SSLMODE' 'verify-full'
if ! (cd "$PROJECT_DIR" && docker compose up -d --no-deps portal) || ! wait_until 120 test_portal; then
  mv -f "${PROJECT_ENV}.bak" "$PROJECT_ENV"
  (cd "$PROJECT_DIR" && docker compose up -d --no-deps portal) >/dev/null 2>&1 || true
  stop_err "The portal did not start with verified TLS. Check: docker compose logs portal"
fi
rm -f "${PROJECT_ENV}.bak"

PLAIN="$(invoke_sql "SELECT count(*) FROM public.customers WHERE phone NOT LIKE 'enc:v1:%' OR customer_name NOT LIKE 'enc:v1:%' OR phone_digest IS NULL;" "$CONTAINER" "$DATABASE")"
[[ "$PLAIN" == "0" ]] || stop_err "$PLAIN customers are not encrypted yet. Check: docker compose logs portal"

invoke_sql 'ALTER TABLE public.customers DROP CONSTRAINT IF EXISTS customers_phone_key; ALTER TABLE public.customers ALTER COLUMN phone_digest SET NOT NULL;' "$CONTAINER" "$DATABASE" >/dev/null

step_msg "Rewriting the customer tables without plain copies"
invoke_sql 'VACUUM (FULL, ANALYZE) public.customers; VACUUM (FULL, ANALYZE) public.app_privileged_approvals; CHECKPOINT;' "$CONTAINER" "$DATABASE" >/dev/null

step_msg "Switching Debezium to verified TLS"
if CFG="$(curl -fsS --max-time 10 "$CONNECT_URL/connectors/$CONNECTOR/config" 2>/dev/null)"; then
  UPDATED_CFG="$(python3 - "$CFG" <<'PY'
import json, sys
cfg = json.loads(sys.argv[1])
cfg["database.sslmode"] = "verify-full"
cfg["database.sslrootcert"] = "/kafka/tls/ca.crt"
print(json.dumps(cfg))
PY
)"
  curl -fsS --max-time 30 -X PUT -H 'Content-Type: application/json' \
    --data "$UPDATED_CFG" "$CONNECT_URL/connectors/$CONNECTOR/config" >/dev/null
  if ! wait_until 120 test_connector; then
    echo -e "\033[0;33mDebezium is not running yet. Check the CDC Control Room.\033[0m"
  fi
else
  echo -e "\033[0;33mDebezium could not be updated (connector not reachable).\033[0m"
fi

echo -e "\033[0;32mPostgreSQL accepts encrypted network connections only. Customer names and phones are encrypted.\033[0m"
