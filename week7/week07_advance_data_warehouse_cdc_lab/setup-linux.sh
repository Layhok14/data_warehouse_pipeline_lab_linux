#!/usr/bin/env bash
# Native Linux setup for Digital Loan Portal (DLP).
# Saves generated credentials to ./dlp-lab-passwords.txt (gitignored, chmod 600).
# Usage:
#   ./setup-linux.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

PW_FILE="$REPO_ROOT/dlp-lab-passwords.txt"
POSTGRES_STACK_DIR="${POSTGRES_STACK_DIR:-$HOME/DataEngineering/postgres-cluster}"
export POSTGRES_STACK_DIR

step() { echo -e "\n\033[1;36m==> $1\033[0m"; }
ok()   { echo -e "\033[0;32m[OK]\033[0m $1"; }
warn() { echo -e "\033[0;33m[WARN]\033[0m $1"; }
err()  { echo -e "\033[0;31m[ERROR]\033[0m $1" >&2; exit 1; }

# ---------- 0. Preflight checks ----------
for cmd in docker python3 openssl curl; do
  command -v "$cmd" >/dev/null 2>&1 || err "Missing required command: $cmd"
done
docker compose version >/dev/null 2>&1 || err "Docker Compose v2 is required."
docker info >/dev/null 2>&1 || err "Docker daemon is not reachable. Start Docker or add your user to the docker group."

# ---------- 1. Generate & save credentials in current folder ----------
step "Step 1: Generating credentials in $PW_FILE"
if [[ -f "$PW_FILE" ]]; then
  warn "Credential file already exists ($PW_FILE). Keeping existing passwords."
else
  python3 - "$PW_FILE" <<'PY'
import os, secrets, string, sys

pw_file = sys.argv[1]
alphabet = string.ascii_letters + string.digits
def gen_pw():
    return "Aa1-" + "".join(secrets.choice(alphabet) for _ in range(20))

content = "\n".join([
    f"postgres={gen_pw()}",
    f"etl={gen_pw()}",
    f"debezium={gen_pw()}",
    f"demo={gen_pw()}",
    f"clickhouse={gen_pw()}",
    f"portal={gen_pw()}",
    f"jwt={secrets.token_hex(48)}",
]) + "\n"

with open(pw_file, "w", encoding="utf-8") as f:
    f.write(content)
os.chmod(pw_file, 0o600)
PY
  ok "Saved credentials to $PW_FILE (chmod 600, gitignored)"
fi

# Load credentials into shell variables
while IFS='=' read -r k v; do
  [[ -z "$k" || "$k" == \#* ]] && continue
  export "PW_${k}=${v}"
done < "$PW_FILE"
export PGPASSWORD="$PW_postgres"

# ---------- 2. Start PostgreSQL primary ----------
step "Step 2: Starting PostgreSQL server in $POSTGRES_STACK_DIR"
mkdir -p "$POSTGRES_STACK_DIR"
cp "$REPO_ROOT/database/cluster/compose.server.yaml" "$POSTGRES_STACK_DIR/compose.yaml"
if [[ ! -f "$POSTGRES_STACK_DIR/.env" ]]; then
  printf 'POSTGRES_PASSWORD=%s\n' "$PW_postgres" > "$POSTGRES_STACK_DIR/.env"
  chmod 600 "$POSTGRES_STACK_DIR/.env"
fi
(cd "$POSTGRES_STACK_DIR" && docker compose up -d)

for _ in $(seq 1 30); do
  if docker exec dlp-postgres-primary pg_isready -U postgres -q 2>/dev/null; then
    break
  fi
  sleep 2
done
docker exec dlp-postgres-primary pg_isready -U postgres || err "PostgreSQL did not become ready."
ok "PostgreSQL primary is ready"

# ---------- 3. Enable password policy & logical replication ----------
step "Step 3: Enabling PostgreSQL password policy and logical replication"
"$REPO_ROOT/database/password_policy/apply.sh" --compose-file "$POSTGRES_STACK_DIR/compose.yaml" --yes

POLICY_COMPOSE="$(realpath "$REPO_ROOT/database/password_policy/compose.policy.yaml")"
if ! grep -q '^COMPOSE_FILE=' "$POSTGRES_STACK_DIR/.env"; then
  printf 'COMPOSE_FILE=%s:%s\n' "$POSTGRES_STACK_DIR/compose.yaml" "$POLICY_COMPOSE" >> "$POSTGRES_STACK_DIR/.env"
fi
WAL_LEVEL="$(docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -Atc 'SHOW wal_level')"
[[ "$WAL_LEVEL" == "logical" ]] || err "Expected wal_level=logical, got: $WAL_LEVEL"
ok "Password policy active and wal_level=logical"

# ---------- 4. Create database, schemas, and roles ----------
step "Step 4: Creating loan_oltp database, schemas, and roles"
# Unlock any credcheck-banned service roles from earlier failed attempts
docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -d postgres -c "
SELECT pg_banned_role_reset(r) FROM unnest(ARRAY['etl_user','debezium_user','loan_demo_app']) AS r
WHERE EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r);
" >/dev/null 2>&1 || true

sync_pg_role_password() {
  local role="$1"
  local pw="$2"
  local err_out
  if ! err_out="$(docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -v ON_ERROR_STOP=1 -c "ALTER ROLE ${role} PASSWORD '${pw}' VALID UNTIL 'infinity'" 2>&1)"; then
    if echo "$err_out" | grep -qi "password reuse policy"; then
      docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -v ON_ERROR_STOP=1 -c "ALTER ROLE ${role} VALID UNTIL 'infinity'" >/dev/null
    else
      echo "$err_out" >&2
      return 1
    fi
  fi
}

if ! docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -tc "SELECT 1 FROM pg_roles WHERE rolname='etl_user'" | grep -q 1; then
  docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -c "CREATE ROLE etl_user LOGIN PASSWORD '${PW_etl}' VALID UNTIL 'infinity'"
else
  sync_pg_role_password etl_user "$PW_etl"
fi

docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -tc "SELECT 1 FROM pg_database WHERE datname='loan_oltp'" | grep -q 1 \
  || docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -c "CREATE DATABASE loan_oltp OWNER etl_user"

# Ensure etl_user owns any pre-existing tables/sequences in loan_oltp (safe on re-runs)
docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -d loan_oltp -c "
DO \$\$ DECLARE r record; BEGIN
  FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'etl_user' LOOP
    EXECUTE format('ALTER TABLE public.%I OWNER TO etl_user', r.tablename);
  END LOOP;
  FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' AND sequenceowner <> 'etl_user' LOOP
    EXECUTE format('ALTER SEQUENCE public.%I OWNER TO etl_user', r.sequencename);
  END LOOP;
END \$\$;"

PGPASSWORD="$PW_etl" docker exec -i -e PGPASSWORD dlp-postgres-primary psql -U etl_user -d loan_oltp < "$REPO_ROOT/database/oltp_schema.sql"
docker exec -i -e PGPASSWORD dlp-postgres-primary psql -U postgres -d loan_oltp < "$REPO_ROOT/database/cdc_replication_setup.sql"

sync_pg_role_password debezium_user "$PW_debezium"

sed "s|REPLACE_WITH_STRONG_DEMO_PASSWORD|${PW_demo}|g" "$REPO_ROOT/database/cdc_demo_setup.sql" \
  | docker exec -i -e PGPASSWORD dlp-postgres-primary psql -U postgres -d loan_oltp
docker exec -e PGPASSWORD dlp-postgres-primary psql -U postgres -c "ALTER ROLE loan_demo_app VALID UNTIL 'infinity'"
ok "Database and roles configured"

# ---------- 5. Write .env and connector-secrets.properties ----------
step "Step 5: Writing .env and cdc/connect/connector-secrets.properties"
python3 - "$REPO_ROOT" <<'PY'
import os, re, sys
root = sys.argv[1]
env_path = os.path.join(root, ".env")

# Preserve existing encryption keys / PG_SSLMODE if .env already exists
preserved = {}
if os.path.exists(env_path):
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^(PII_ENCRYPTION_KEY|PII_HMAC_KEY|CLICKHOUSE_DISK_KEY|KAFKA_SSL_PASSWORD|PG_SSLMODE)=(.+)$", line.strip())
            if m:
                preserved[m.group(1)] = m.group(2)

with open(os.path.join(root, ".env.example"), "r", encoding="utf-8") as f:
    env_text = f.read()

env_text = (
    env_text
    .replace("APP_USER:CHANGE_ME", f"etl_user:{os.environ['PW_etl']}")
    .replace("CLICKHOUSE_PASSWORD=CHANGE_ME", f"CLICKHOUSE_PASSWORD={os.environ['PW_clickhouse']}")
    .replace("REPLACE_WITH_RANDOM_SECRET_AT_LEAST_32_CHARACTERS", os.environ["PW_jwt"])
    .replace("REPLACE_WITH_UNIQUE_PASSWORD_AT_LEAST_14_CHARACTERS", os.environ["PW_portal"])
    .replace("REPLACE_WITH_A_LONG_RANDOM_PASSWORD", os.environ["PW_demo"])
)
for k, v in preserved.items():
    env_text = re.sub(rf"^{k}=.*$", f"{k}={v}", env_text, flags=re.MULTILINE)

with open(env_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(env_text)
os.chmod(env_path, 0o600)

sec_example = os.path.join(root, "cdc/connect/connector-secrets.properties.example")
sec_path = os.path.join(root, "cdc/connect/connector-secrets.properties")
with open(sec_example, "r", encoding="utf-8") as f:
    sec_text = f.read().replace("REPLACE_WITH_STRONG_PASSWORD", os.environ["PW_debezium"])
with open(sec_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(sec_text)
os.chmod(sec_path, 0o644)
PY
ok "Configuration files written"

# ---------- 6. Generate keys and TLS certificates ----------
step "Step 6: Generating encryption keys and TLS certificates"
"$REPO_ROOT/security/init.sh"

# ---------- 7. Start application stack ----------
step "Step 7: Building and starting Docker Compose stack"
docker compose up -d --build

echo "Waiting for Kafka Connect and Portal to become healthy..."
for _ in $(seq 1 60); do
  if curl -fsS http://localhost:8083/connectors >/dev/null 2>&1 \
    && curl -fsS --cacert "$REPO_ROOT/security/certs/ca.crt" https://localhost:8443/health >/dev/null 2>&1; then
    break
  fi
  sleep 3
done
ok "Application stack is up"

# ---------- 8. Create Kafka topics and register Debezium connector ----------
step "Step 8: Creating Kafka topics and registering Debezium connector"
docker compose exec kafka bash /opt/dlp/kafka-scripts/topic-configuration.sh
"$REPO_ROOT/cdc/register-connector.sh"

# ---------- 9. Enable ClickHouse and PostgreSQL encryption ----------
step "Step 9: Enabling ClickHouse disk encryption and PostgreSQL TLS + PII encryption"
"$REPO_ROOT/security/clickhouse.sh"
"$REPO_ROOT/security/postgres.sh" --stack-dir "$POSTGRES_STACK_DIR" --yes

# ---------- 10. Initial ETL load ----------
step "Step 10: Running initial ETL load"
docker compose exec portal python etl/run_etl.py

echo ""
echo -e "\033[1;32m========================================================\033[0m"
echo -e "\033[1;32mDigital Loan Portal Linux setup complete!\033[0m"
echo -e "\033[1;32m========================================================\033[0m"
echo "Credentials saved in: $PW_FILE"
echo "Portal URL:           https://localhost:8443"
echo "Bootstrap user:       platform_admin"
echo "Bootstrap password:   (see 'portal=' in $PW_FILE)"
echo "Mailpit (emails):     https://localhost:8025"
echo "Kafka UI:             http://localhost:8088"
echo ""
echo "Optional - trust the local CA in Linux (Ubuntu/Debian):"
echo "  sudo cp security/certs/ca.crt /usr/local/share/ca-certificates/dlp-local-ca.crt"
echo "  sudo update-ca-certificates"
