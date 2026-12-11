# Linux Setup Guide

Native Linux setup for the Digital Loan Portal (PostgreSQL 17, ClickHouse, Kafka, Debezium CDC, FastAPI portal, Mailpit).

## Prerequisites

- **Linux (x86_64/arm64)** with ~6 GB free RAM and ~15 GB free disk
- **Docker Engine** + **Docker Compose v2**
- `bash`, `python3`, `openssl`, `curl`

Make sure Docker is running and accessible without `sudo`:

```bash
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
newgrp docker
docker info --format '{{.ServerVersion}}'
```

> **If you see `docker-credential-desktop: executable file not found`**, remove `"credsStore"` from `~/.docker/config.json`:
> ```bash
> python3 -c 'import json,os; p=os.path.expanduser("~/.docker/config.json"); d=json.load(open(p)); d.pop("credsStore",None); json.dump(d,open(p,"w"),indent=2)'
> ```

---

## Quick Setup (Recommended)

Run the end-to-end Linux setup script from the repository root:

```bash
./setup-linux.sh
```

The script is idempotent and safe to re-run. It automatically:

1. Generates strong passwords (14+ chars, upper/lower/digit/symbol) and saves them to **`./dlp-lab-passwords.txt`** (`chmod 600`, gitignored).
2. Starts PostgreSQL (`dlp-postgres-primary`) in `$HOME/DataEngineering/postgres-cluster` (override with `POSTGRES_STACK_DIR`).
3. Builds `dlp-postgres:17`, enables the `credcheck` password policy and `wal_level=logical` via `database/password_policy/apply.sh`.
4. Creates `loan_oltp`, `etl_user`, `debezium_user`, `loan_demo_app`, tables, and the Debezium publication.
5. Writes `.env` and `cdc/connect/connector-secrets.properties` (both gitignored).
6. Generates encryption keys and TLS certificates in `security/certs/` via `security/init.sh`.
7. Builds and starts the Docker Compose stack (`docker compose up -d --build`).
8. Creates Kafka topics and registers the Debezium connector via `cdc/register-connector.sh`.
9. Enables ClickHouse disk encryption (`security/clickhouse.sh`) and PostgreSQL TLS + PII encryption (`security/postgres.sh`).
10. Runs the initial ETL load into ClickHouse.

---

## Connecting to the Web Portal

- **Portal:** `https://localhost:8443` (`http://localhost:8000` redirects to HTTPS)
- **Username:** `platform_admin`
- **Password:**
  ```bash
  grep '^portal=' dlp-lab-passwords.txt | cut -d= -f2-
  ```

On first sign-in you will be prompted to set a new password (14+ chars with uppercase, lowercase, digit, and symbol).

### Trusting the Local CA (Optional)

To remove browser certificate warnings for `https://localhost:8443`:

- **Ubuntu / Debian:**
  ```bash
  sudo cp security/certs/ca.crt /usr/local/share/ca-certificates/dlp-local-ca.crt
  sudo update-ca-certificates
  ```
- **Arch:** copy to `/etc/ca-certificates/trust-source/anchors/dlp-local-ca.crt` and run `sudo update-ca-trust`.
- **Fedora:** copy to `/etc/pki/ca-trust/source/anchors/dlp-local-ca.crt` and run `sudo update-ca-trust`.
- **Chrome / Firefox:** import `security/certs/ca.crt` under browser **Settings → Certificates → Authorities** and restart the browser.

### Other Local UIs

| Service | URL |
|---|---|
| API Docs (Swagger) | `https://localhost:8443/docs` |
| Mailpit (reset emails) | `https://localhost:8025` |
| Kafka UI | `http://localhost:8088` |
| Kafka Connect API | `http://localhost:8083` |

---

## Everyday Operations

```bash
# Start PostgreSQL + app stack
(cd "$HOME/DataEngineering/postgres-cluster" && docker compose up -d)
docker compose up -d

# Stop (never add -v unless you want to wipe Kafka/ClickHouse volumes)
docker compose down

# Run batch ETL manually
docker compose exec portal python etl/run_etl.py

# Health checks
curl --cacert security/certs/ca.crt https://localhost:8443/health
curl --cacert security/certs/ca.crt https://localhost:8123/ping
curl -s http://localhost:8083/connectors/loan-oltp-postgres-source/status
```

## Individual Linux Scripts

| Script | Purpose |
|---|---|
| `./setup-linux.sh` | Full idempotent setup |
| `./database/password_policy/apply.sh` | Build `dlp-postgres:17` and enable `credcheck` + `wal_level=logical` |
| `./security/init.sh` | Generate `.env` encryption keys and TLS certs (`--renew` to renew) |
| `./cdc/register-connector.sh` | Create or update the Debezium PostgreSQL connector |
| `./security/clickhouse.sh` | Move ClickHouse data parts to `encrypted_disk` |
| `./security/postgres.sh` | Enable PostgreSQL TLS, encrypt PII columns, switch portal & Debezium to `verify-full` |

## Resetting from Scratch

To wipe all containers, volumes, generated certs, and local secrets:

```bash
docker compose down -v
(cd "$HOME/DataEngineering/postgres-cluster" && docker compose down -v)
rm -rf .env dlp-lab-passwords.txt security/certs cdc/connect/connector-secrets.properties "$HOME/DataEngineering/postgres-cluster"
./setup-linux.sh
```
