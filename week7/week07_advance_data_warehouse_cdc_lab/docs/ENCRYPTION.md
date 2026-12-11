# Encryption

How data is protected in transit and at rest, how to set it up, and how to operate it. Run every command in PowerShell from the project root.

## 1. Overview

### In transit

Every connection that carries data uses TLS 1.2 or 1.3 with certificates from a local certificate authority (CA). Plain-text connections are refused.

| Connection | Protection | Plain text |
|---|---|---|
| Browser to portal | HTTPS on port 8443, HSTS | Port 8000 only redirects to HTTPS and answers `/health` |
| Portal, ETL, Debezium to PostgreSQL | TLS, certificate checked (`verify-full`) | Refused |
| Standbys to primary (replication) | TLS, certificate checked | Refused |
| Other projects (Airflow, DBeaver) to PostgreSQL | TLS (their default `prefer` encrypts) | Refused |
| Services to Kafka | TLS, certificate checked | Refused |
| Portal, consumer to ClickHouse | HTTPS, certificate checked | Ports 8123 and 9000 closed |
| Portal to mail server | STARTTLS, certificate checked | Refused |
| Mailpit inbox | HTTPS | Refused |

Not encrypted, and reachable only from this computer: the Kafka Connect API (8083), Kafka UI (8088), and Kafka's internal controller port. They carry configuration, not customer data.

### At rest

| Data | Protection |
|---|---|
| Customer name and phone in PostgreSQL | AES-256-GCM in the portal before storage (`app/pii.py`). Database files, standbys, dumps, WAL, Kafka and CDC events hold only ciphertext |
| Finding a customer by phone | Keyed hash (HMAC-SHA-256) in `customers.phone_digest`, which also keeps phone numbers unique |
| Change requests that contain customer data | Same field encryption |
| ClickHouse warehouse | ClickHouse encrypted disk, AES-256-CTR |
| Phone numbers in the warehouse | Masked (`••••••678`); names are readable for reporting |
| Backups | Encrypted as they are written (CMS, AES-256-GCM) to a backup certificate; only the holder of `backup.key` can read them |

Not protected at rest by this project: the rest of PostgreSQL (loan amounts, purposes, users and audit logs), Kafka's files, and Docker's disk in general. For those, turn on **BitLocker** for drive C: (needs administrator rights). It covers everything on the computer.

## 2. Keys

`security/init.ps1` creates them once. Losing a key makes the data it protects unreadable, and there is no recovery.

| Key | Where | Protects | If lost |
|---|---|---|---|
| `PII_ENCRYPTION_KEY` | `.env` | Customer names and phones | They cannot be read |
| `PII_HMAC_KEY` | `.env` | Phone lookups | Phone search and uniqueness stop working |
| `CLICKHOUSE_DISK_KEY` | `.env` | Warehouse | Rebuild the warehouse with the ETL; raw CDC history is lost |
| `KAFKA_SSL_PASSWORD` | `.env` | Kafka key store | Run `init.ps1 -Renew` |
| `ca.key` | `security/certs` | Signs every certificate | Create a new CA, renew and trust it again |
| `backup.key` | `security/certs` | Backups | Backups cannot be restored |

**Copy the four `.env` keys, `ca.key` and `backup.key` to a password manager or an encrypted USB drive now.** Then keep `backup.key` off this computer: backups stay safe even if the computer is lost. `security/certs` and `.env` are ignored by Git and readable only by your Windows account.

## 3. Setup

Done once, in this order.

1. **Keys and certificates.**
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\security\init.ps1
   ```
   Add `-PortalNames` with another name or address if you open the portal from other devices.
2. **Start everything with TLS.** ClickHouse needs about a minute to start.
   ```powershell
   docker compose up -d --build
   ```
3. **Move the warehouse onto the encrypted disk.**
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\security\clickhouse.ps1
   ```
4. **PostgreSQL.** Asks for the `postgres` password. It turns on TLS on all three nodes, refuses unencrypted connections, prepares the `customers` table, restarts the portal with verified TLS, encrypts existing customer rows, rewrites the tables so no plain copy remains, and switches Debezium to verified TLS. If a step fails it goes back.
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\security\postgres.ps1
   ```
5. **Trust the CA in Windows**, so the browser accepts the portal. Windows asks you to confirm.
   ```powershell
   Import-Certificate -FilePath .\security\certs\ca.crt -CertStoreLocation Cert:\CurrentUser\Root
   ```
   Then open https://localhost:8443. On another device, install `ca.crt` the same way or accept the warning.
6. **Update tools.** DBeaver, PostgreSQL connection, SSL tab: tick "Use SSL", mode `require` (or `verify-full` with `security\certs\ca.crt`). DBeaver, ClickHouse connection: enable SSL; port 8123 now speaks HTTPS.
7. **Old plain backups.** `backup.ps1 -ListPlain` lists them. Encrypt the ones you keep with `-Protect`; delete the rest.

## 4. Operations

### Backups

```powershell
$b = '.\security\backup.ps1'
powershell -NoProfile -ExecutionPolicy Bypass -File $b                     # loan_oltp, no administrator password
powershell -NoProfile -ExecutionPolicy Bypass -File $b -All                # every database
powershell -NoProfile -ExecutionPolicy Bypass -File $b -Protect <file>     # encrypt an existing file
powershell -NoProfile -ExecutionPolicy Bypass -File $b -ListPlain          # find unencrypted backups

$r = '.\security\restore.ps1'
powershell -NoProfile -ExecutionPolicy Bypass -File $r -File <backup> -Check                 # readable?
powershell -NoProfile -ExecutionPolicy Bypass -File $r -File <backup> -Into loan_restore     # into a NEW database
powershell -NoProfile -ExecutionPolicy Bypass -File $r -File <backup> -Decrypt <file>        # plain copy
```

`restore.ps1` needs `backup.key`; give `-KeyFile` when it is kept elsewhere. A restore never overwrites an existing database. `apply.ps1` and `cluster.ps1 -Action enable` encrypt their safety dumps the same way.

### Certificates

Server certificates last 825 days; the CA lasts 10 years. Renew before they expire, then restart the services:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\security\init.ps1 -Renew
docker compose up -d --force-recreate
powershell -NoProfile -ExecutionPolicy Bypass -File .\security\postgres.ps1   # copies the new certificate to every node
```

### Checks

| Check | Expected |
|---|---|
| `Invoke-RestMethod https://localhost:8443/health` | `status: ok` (after trusting the CA) |
| `http://localhost:8000` in a browser | Moves to `https://localhost:8443` |
| `cluster.ps1 -Action status` | `No problems.` |
| CDC Control Room | All checks green |
| `backup.ps1` then `restore.ps1 -Check` | `Backup is readable` |

## 5. Notes

- **Partial name search reads up to 5,000 recent applications** and filters them in the portal, because names are encrypted. Phone search must be the exact number.
- **Data from before encryption still exists in some places**: CDC events in Kafka (until Kafka's retention removes them) and in ClickHouse's `cdc_events`, PostgreSQL's WAL until it is recycled, and old backups. Encrypted disks or BitLocker cover the first; ask before deleting raw event history.
- **The warehouse key is needed at every ClickHouse start.** Do not remove `CLICKHOUSE_DISK_KEY` from `.env`.
- **Keys are rotated by re-encrypting**: not automated. Ask before changing `PII_ENCRYPTION_KEY`; a new value without re-encryption makes existing customers unreadable.
- **The CA key can create certificates that every service trusts.** Keep it as safe as the database password.
- **Tested** on a separate copy upgraded from the previous version: every row above verified, plain-text connections refused, files searched for customer names, rebuild and failover with TLS, and backup, restore, wrong key and tampered file.

## 6. Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| Browser warns about the certificate | CA not trusted on this device | Step 5 of the setup |
| `docker compose` says a variable is missing | Keys not created | `security\init.ps1` |
| ClickHouse does not start: `CLICKHOUSE_DISK_KEY` | Key missing or changed | Restore the key in `.env` |
| Portal log: `Customer data is stored unencrypted` | `postgres.ps1` not run yet | Run it |
| Other project: `no pg_hba.conf entry ... no encryption` | It connects with `sslmode=disable` | Set `sslmode=require` in that project |
| DBeaver cannot connect | SSL not enabled in the connection | Step 6 of the setup |
| Backup: `permission denied for sequence` | `postgres.ps1` not run yet | Run it |
| Kafka tools: `Connection ... disconnected` | Plain-text client | Add `--command-config /opt/dlp/kafka-tls/client-ssl.properties` |
