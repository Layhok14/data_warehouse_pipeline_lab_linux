# Digital Loan Portal (DLP)

Loan origination for banks and microfinance institutions with maker-checker controls, real-time CDC (Debezium + Kafka) into ClickHouse, batch ETL for portfolio analytics, TLS everywhere, and encryption at rest.

**Version 1.0.0** (`VERSION`). Built for **native Linux** with Docker Compose.

## Architecture

```text
                       Browser
                          |
                Loan portal & API (FastAPI, HTTPS :8443)
                          |
       +------------------+------------------------------+
       |                                                 |
 PostgreSQL 17 (OLTP, :5432)                      ClickHouse (warehouse, :8123)
   dlp-postgres-primary                              dim_*, fact_*  <--- Python ETL
       |                                             cdc_events     <--- CDC consumer
       +--> Debezium (Kafka Connect) --> Kafka --------------------------+
```

- **ETL** owns `dim_*` and `fact_*`; **CDC** lands raw events in `cdc_events` only.
- PostgreSQL runs as its own Compose project (`dlp-postgres`) in `$HOME/DataEngineering/postgres-cluster` on the shared `dlp-database` network.

## Services

| Service | Container | Address |
|---|---|---|
| Loan portal & API | `dlp-portal` | `https://localhost:8443` (`/docs` for Swagger) |
| PostgreSQL 17 | `dlp-postgres-primary` | `localhost:5432` (TLS required) |
| ClickHouse | `dlp-clickhouse` | `https://localhost:8123` |
| Apache Kafka | `dlp-kafka` | `localhost:29092` (TLS only) |
| Debezium Connect | `dlp-kafka-connect` | `http://localhost:8083` |
| CDC consumer | `dlp-cdc-consumer` | Kafka → ClickHouse `cdc_events` |
| Kafka UI | `dlp-kafka-ui` | `http://localhost:8088` |
| Mailpit | `dlp-mail` | `https://localhost:8025` |

## Quick Start (Linux)

Requires Linux, Docker Engine + Compose v2, `bash`, `python3`, `openssl`, `curl`, and ~6 GB free RAM. See [docs/SETUP.md](docs/SETUP.md) for full details.

```bash
./setup-linux.sh
```

This generates credentials in `./dlp-lab-passwords.txt` (gitignored, `chmod 600`), sets up PostgreSQL with `credcheck` + logical replication, creates TLS certificates and encryption keys, starts all containers, registers Debezium, enables ClickHouse & PostgreSQL encryption, and runs the initial ETL.

Sign in at `https://localhost:8443` as `platform_admin` using the `portal=` password from `./dlp-lab-passwords.txt`.

## Everyday Commands

```bash
# Start / stop
(cd "$HOME/DataEngineering/postgres-cluster" && docker compose up -d)
docker compose up -d
docker compose down          # never add -v unless wiping data

# Rebuild one service
docker compose up -d --build --no-deps portal
docker compose up -d --build --no-deps cdc-consumer

# Run batch ETL
docker compose exec portal python etl/run_etl.py

# Health checks
curl --cacert security/certs/ca.crt https://localhost:8443/health
curl --cacert security/certs/ca.crt https://localhost:8123/ping
curl -s http://localhost:8083/connectors/loan-oltp-postgres-source/status
```

## Project Structure

```text
setup-linux.sh             End-to-end native Linux setup
app/                       Loan portal (FastAPI + static UI)
cdc/                       Debezium connector, register-connector.sh, Kafka topics, consumer
database/                  PostgreSQL schemas, password_policy/apply.sh, cluster compose files
security/                  init.sh, clickhouse.sh, postgres.sh, TLS & disk configs
etl/                       PostgreSQL -> ClickHouse batch ETL
warehouse/                 ClickHouse schemas and analytical queries
tests/                     Unit tests (pytest)
docs/                      Setup, demo, security, encryption, and SOP docs
docker-compose.yml         Main application stack (project "dlp")
```

## Documentation

- [Linux Setup Guide](docs/SETUP.md)
- [Demo Walkthrough](docs/DEMO.md)
- [Encryption](docs/ENCRYPTION.md)
- [Password Policy](docs/PASSWORD-POLICY.md)
- [Security](docs/SECURITY.md)
- [PostgreSQL Cluster](docs/POSTGRES-CLUSTER.md)
- [Loan Processing SOP](docs/SOP-LOAN-PROCESSING.md)

## Development

```bash
pip install -r requirements-dev.txt
ruff check .
ruff format .
pytest -q
```
