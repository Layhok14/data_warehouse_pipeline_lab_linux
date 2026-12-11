#!/usr/bin/env bash
# Creates the local certificate authority, server certificates, the backup key pair,
# and the encryption keys in .env. Existing keys are never replaced; pass --renew
# to renew certificates.
# Usage:
#   ./security/init.sh [--renew] [--env-file PATH]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_ROOT/.env"
CERTS_DIR="$SCRIPT_DIR/certs"
RENEW=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --renew) RENEW=1; shift ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

stop_err() { echo -e "\033[0;31mSTOPPED: $1\033[0m" >&2; exit 1; }

[[ -f "$ENV_FILE" ]] || stop_err ".env not found: $ENV_FILE"
command -v openssl >/dev/null 2>&1 || stop_err "openssl is required."
command -v python3 >/dev/null 2>&1 || stop_err "python3 is required."

# ---------- 1. Ensure encryption keys exist in .env ----------
python3 - "$ENV_FILE" <<'PY'
import base64, os, re, secrets, sys

env_path = sys.argv[1]
with open(env_path, "r", encoding="utf-8") as f:
    lines = f.read().splitlines()

def b64url(n):
    return base64.urlsafe_b64encode(secrets.token_bytes(n)).decode().rstrip("=")

def kafka_pw():
    return base64.b64encode(secrets.token_bytes(24)).decode().rstrip("=").replace("+", "A").replace("/", "B")

wanted = [
    ("PII_ENCRYPTION_KEY", lambda: b64url(32)),
    ("PII_HMAC_KEY", lambda: b64url(32)),
    ("CLICKHOUSE_DISK_KEY", lambda: secrets.token_hex(32)),
    ("KAFKA_SSL_PASSWORD", kafka_pw),
]

added = []
for name, gen in wanted:
    if any(re.match(rf"^{name}=.+$", l) for l in lines):
        continue
    val = gen()
    replaced = False
    for i, l in enumerate(lines):
        if re.match(rf"^{name}=\s*$", l):
            lines[i] = f"{name}={val}"
            replaced = True
            break
    if not replaced:
        if not added:
            lines.append("")
            lines.append("# Encryption keys (security/init.sh). Losing them makes encrypted data unreadable: keep a copy offline.")
        lines.append(f"{name}={val}")
    added.append(name)

if added:
    tmp = env_path + ".new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, env_path)
    print("Added to .env:", ", ".join(added))
PY

KAFKA_SSL_PASSWORD="$(grep -E '^KAFKA_SSL_PASSWORD=' "$ENV_FILE" | head -n1 | cut -d= -f2- | tr -d '\r')"
[[ -n "$KAFKA_SSL_PASSWORD" ]] || stop_err "KAFKA_SSL_PASSWORD is empty in $ENV_FILE"

# ---------- 2. Create certificates ----------
mkdir -p "$CERTS_DIR"
chmod 700 "$CERTS_DIR"

HOST_LOWER="$(hostname | tr '[:upper:]' '[:lower:]')"
LAN_IPS="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | grep -vE '^(127|169\.254)\.' || true)"

PORTAL_SAN="DNS:localhost,IP:127.0.0.1,DNS:portal,DNS:dlp-portal"
if [[ "$HOST_LOWER" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]]; then
  PORTAL_SAN="${PORTAL_SAN},DNS:${HOST_LOWER}"
fi
for ip in $LAN_IPS; do
  PORTAL_SAN="${PORTAL_SAN},IP:${ip}"
done

(
  umask 077
  cd "$CERTS_DIR"

  if [[ ! -f ca.key ]]; then
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out ca.key 2>/dev/null
    openssl req -x509 -new -key ca.key -sha256 -days 3650 -subj "/CN=Digital Loan Portal Local CA" \
      -addext "basicConstraints=critical,CA:true,pathlen:0" \
      -addext "keyUsage=critical,keyCertSign,cRLSign" \
      -out ca.crt
    echo "created ca"
  fi

  issue() {
    local name="$1"
    local san="$2"
    if [[ -f "$name.crt" && "$RENEW" != "1" ]] && openssl x509 -in "$name.crt" -noout -checkend 2592000 >/dev/null 2>&1; then
      return
    fi
    [[ -f "$name.key" ]] || openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$name.key" 2>/dev/null
    openssl req -new -key "$name.key" -subj "/CN=$name" -out "$name.csr"
    printf 'basicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth,clientAuth\nsubjectAltName=%s\n' "$san" > "$name.ext"
    openssl x509 -req -in "$name.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -days 825 -sha256 -extfile "$name.ext" -out "$name.crt" 2>/dev/null
    rm -f "$name.csr" "$name.ext"
    echo "issued $name"
  }

  issue postgres   "DNS:postgres,DNS:postgres-lab,DNS:dlp-postgres-primary,DNS:dlp-postgres-standby1,DNS:dlp-postgres-standby2,DNS:localhost,IP:127.0.0.1"
  issue clickhouse "DNS:clickhouse,DNS:dlp-clickhouse,DNS:localhost,IP:127.0.0.1"
  issue kafka      "DNS:kafka,DNS:dlp-kafka,DNS:localhost,IP:127.0.0.1"
  issue mailpit    "DNS:mailpit,DNS:dlp-mail,DNS:localhost,IP:127.0.0.1"
  issue portal     "$PORTAL_SAN"

  if [[ ! -f kafka.p12 || kafka.crt -nt kafka.p12 ]] || ! KAFKA_SSL_PASSWORD="$KAFKA_SSL_PASSWORD" openssl pkcs12 -in kafka.p12 -passin env:KAFKA_SSL_PASSWORD -noout >/dev/null 2>&1; then
    KAFKA_SSL_PASSWORD="$KAFKA_SSL_PASSWORD" openssl pkcs12 -export \
      -inkey kafka.key -in kafka.crt -certfile ca.crt -name kafka \
      -passout env:KAFKA_SSL_PASSWORD -out kafka.p12
  fi
  printf '%s' "$KAFKA_SSL_PASSWORD" > kafka.pass

  if [[ ! -f backup.crt ]]; then
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out backup.key 2>/dev/null
    openssl req -x509 -new -key backup.key -sha256 -days 3650 -subj "/CN=Digital Loan Portal backups" \
      -addext "keyUsage=critical,keyEncipherment" -out backup.crt
    echo "created backup key pair"
  fi

  chmod 644 ./*.crt
  # Containers run as non-root users that need to read mounted service keys/keystores
  chmod 644 kafka.p12 kafka.pass clickhouse.key mailpit.key portal.key
)

echo -e "\033[0;32mCertificates are in $CERTS_DIR\033[0m"
echo "Back up ca.key, backup.key and the keys in .env to a safe place outside this computer."
