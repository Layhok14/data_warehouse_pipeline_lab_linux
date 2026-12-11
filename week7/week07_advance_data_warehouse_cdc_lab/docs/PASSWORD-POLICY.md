# PostgreSQL Password Policy

How `dlp-postgres-primary` enforces the Digital Loan Portal's password rules, how to operate it, and how to test it. Run every command in PowerShell from the project root.

| | |
|---|---|
| Server | `dlp-postgres-primary`, PostgreSQL 17 |
| Active since | 1 December 2026 |
| Extensions | `credcheck` (rules), `pg_cron` (timed unlock) |
| Files | `database/password_policy/` |

## 1. Rules

| Rule | Portal | PostgreSQL: people | PostgreSQL: service accounts |
|---|---|---|---|
| 14+ characters with upper, lower, number, symbol | Yes | Yes | Yes |
| Password may not contain the username | No | Yes | Yes |
| No reuse | Last 5 | 450 days, at least the last 5 | 450 days, at least the last 5 |
| Expires | 60 days | 60 days | Never, if set with `VALID UNTIL 'infinity'` |
| Locks after 3 failures | 60 minutes | 60 minutes | Never |
| Must change at first sign-in | Yes | No | No |

Service accounts are `etl_user`, `debezium_user`, `loan_demo_app`, `airflow`, `pfms_user` and `replicator` (see [POSTGRES-CLUSTER.md](POSTGRES-CLUSTER.md)). They are never locked, because anyone able to reach the port could otherwise stop the portal, CDC or Airflow with three wrong passwords. The `postgres` superuser is not locked either.

The rules apply when a password is set. Passwords that existed before the policy keep working until they are changed.

## 2. Operations

Open a session as administrator:

```powershell
docker exec -it dlp-postgres-primary psql -U postgres -W
```

| Task | Command |
|---|---|
| Add a person | `CREATE ROLE name LOGIN PASSWORD '...';` |
| Change a person's password | `ALTER ROLE name PASSWORD '...';` |
| Change a service password | `ALTER ROLE name PASSWORD '...' VALID UNTIL 'infinity';` |
| Block an account now | `ALTER ROLE name NOLOGIN;` |
| See locked accounts | `SELECT r.rolname, b.failure_count, b.banned_date FROM pg_banned_role b JOIN pg_roles r ON r.oid = b.roleid WHERE b.banned_date IS NOT NULL;` |
| Unlock an account now | `SELECT pg_banned_role_reset('name');` |
| See expiry dates | `SELECT rolname, rolvaliduntil FROM pg_roles WHERE rolcanlogin;` |

### Rotate the project's service passwords

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\database\password_policy\rotate.ps1
```

The script asks for the administrator password, gives `etl_user`, `loan_demo_app` and `debezium_user` new never-expiring passwords, updates `.env` and `connector-secrets.properties`, restarts the portal and Debezium, and checks them. If a check fails it puts the old passwords and files back. Allow a minute of downtime.

Afterwards, update saved DBeaver connections: copy the `etl_user` password from `PG_DSN` in `.env`. Old notebooks in `a. jupyter` name `etl_user` too, but none holds the password in use on 1 December.

### Change the postgres password

Airflow's `banking_batch_etl` signs in as `postgres` (`PG_USER` and `PG_PASSWORD` in the Airflow environment), so update both together:

1. Pause the DAG.
2. `ALTER ROLE postgres PASSWORD '...' VALID UNTIL 'infinity';`
3. Update `PG_PASSWORD` for Airflow and recreate its containers. Update `POSTGRES_PASSWORD` in `postgres-cluster\compose.yaml` and saved DBeaver connections.
4. Run the DAG once, then unpause it.

A separate, limited account for that DAG would be safer than the superuser.

### Add a service account

Add its name to `credcheck.whitelist_auth_failure` in `compose.policy.yaml`, run `apply.ps1`, and set its password with `VALID UNTIL 'infinity'`.

### Apply, change or remove the policy

The server restarts, and everything using it is disconnected for about a minute. Check for running Airflow jobs first.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\database\password_policy\apply.ps1           # apply
powershell -NoProfile -ExecutionPolicy Bypass -File .\database\password_policy\apply.ps1 -Remove   # remove
```

`apply.ps1` backs up every database to `backups/`, stops if the data volume is not the expected one, and restores the original server if verification fails.

## 3. Notes

- **The data volume of the primary is named in `PRIMARY_VOLUME` in `postgres-cluster\.env`.** It changes after a failover; never edit it by hand. A wrong name is refused and never starts an empty server.
- **The rules live only in `compose.policy.yaml`.** `compose.yaml` in `postgres-cluster` defines the plain server, and the `.env` file beside it loads both, so `docker compose up -d` in that folder keeps the policy. Test changes on a separate server first.
- **`\password` in psql is refused.** It sends a pre-hashed password, which cannot be checked. Use `ALTER ROLE`. The server hides the password in its log, but psql may keep the command in its history, so do not run it on a shared computer.
- **Reuse relies on the 450-day interval.** `credcheck` also records rejected passwords, so with the 5-entry count alone, five failed attempts would allow an old password again.
- **Keep `credcheck.password_ignore_case` off.** When on, the upper and lower case rules stop working without warning.
- **You cannot set an expiry date in the past or within 60 days.** Use `NOLOGIN` to block an account.
- **A password change sets a 60-day expiry**, including for service accounts, unless `VALID UNTIL 'infinity'` is given. A service with an expired password stops.
- **Locks are held in memory.** A server restart clears them.
- **Local connections need a password** since 1 December. `apply.ps1` and `test.ps1` ask for the administrator password, or use `$env:PGPASSWORD` if set, and do not store it. If it is lost, someone with Docker access can recover by editing `pg_hba.conf`, so protect access to Docker.
- **Backups made by `apply.ps1` contain password hashes.** Git ignores `backups/`; store them safely and delete old ones.

## 4. Testing

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\database\password_policy\test.ps1
```

It asks for the administrator password, takes one to two minutes and can run while the server is in use. It creates one temporary account (`policy_test_` and a number) and removes it at the end, even after an error. Real accounts are only read. The exit code is 0 when everything passes and 1 otherwise.

| Option | Effect |
|---|---|
| `-WaitForRelease` | Waits for the automatic unlock, a little over 60 minutes |
| `-SkipServices` | Skips the portal and CDC checks |
| `-Container`, `-Network` | Test another server |

| Section | Checks |
|---|---|
| 1. Configuration | Every setting, and the unlock job |
| 2. Complexity | Each rule refuses a password that breaks it |
| 3. Reuse and expiry | Earlier and current passwords, 60 days, never-expiring service passwords |
| 4. Lockout | 2 failures allowed, 3 lock, no early release, manual unlock, nothing in the log |
| 5. Service accounts | None will expire; lists accounts that can be locked |
| 6. Services | Replication slot, portal, Debezium |

Run it after applying the policy, after rotating a password, after a PostgreSQL upgrade, and every month.

### Results

| Date | Server | Result |
|---|---|---|
| 1 Dec 2026 | `dlp-postgres-primary`, 90-day rule, before local passwords were required | 46 passed, 0 failed |
| 1 Dec 2026 | Separate server with local passwords and the 60-day rule | 43 passed, 0 failed (services skipped) |
| 1 Dec 2026 | Plain PostgreSQL 17 without the policy | 8 passed, 29 failed, as intended: the script detects a missing policy |

Not covered by the script:

- The automatic unlock after 60 minutes, unless `-WaitForRelease` is used. It was tested on a separate server with a 20-second limit.
- That service accounts are never locked. Testing it needs failed sign-ins on real accounts. It was tested on a separate server.
- Refusal of an expired password. It was tested on a separate server.

## 5. Troubleshooting

| Message or symptom | Cause | Action |
|---|---|---|
| `password length should match the configured credcheck...` | Rule not met | Choose a password that meets section 1 |
| `Cannot use this credential following the password reuse policy` | Used in the last 450 days, or rejected earlier | Choose a new password |
| `rejecting connection, user '...' has been banned` | Locked | Wait 60 minutes or unlock |
| `password authentication failed` with the right password | Expired | Set a new password |
| Accounts stay locked after 60 minutes | Unlock job failed | `SELECT * FROM cron.job_run_details ORDER BY runid DESC LIMIT 5;` |
| A service stopped after a password change | Secret not updated, or expiry not set to `infinity` | See "Rotate the project's service passwords" |
| Airflow containers unhealthy after a restart | Their health check takes about 9 of 10 allowed seconds | Wait a few minutes; raise the limit to 30 seconds |
| Server does not start after `apply.ps1` | See `docker logs dlp-postgres-primary` | `apply.ps1 -Remove` |
| Portal shows Request failed (500) and the log says `password authentication failed for user "etl_user"` | Wrong data volume, or the password changed | `docker inspect dlp-postgres-primary` must show the volume in `PRIMARY_VOLUME` |

## 6. Open items

| Item | Needs |
|---|---|
| Run `rotate.ps1`: the three project passwords predate the policy and do not meet it | Administrator password |
| Run `test.ps1` on `dlp-postgres-primary` with the 60-day rule | Administrator password |
| Change the `postgres` password, which is plain text in `compose.yaml` | Server owner, together with Airflow |
| Give `banking_batch_etl` its own limited account instead of `postgres` | Airflow owner |
| Remove test accounts `credcheck_test` and `credcheck_lock_test` | Server owner |
| Raise the Airflow health check limit | Airflow owner |
