# Security

A hardened baseline for release 1.0. It has not been certified or independently penetration-tested; see "Known gaps" before a production rollout.

## Accounts and sessions

- Passwords are stored as PBKDF2-HMAC-SHA256 (310,000 rounds, random salt). They need 14 or more characters with upper and lower case, a number and a symbol, expire after 60 days, and the last 5 cannot be reused.
- Three failed sign-ins lock an account for 60 minutes. A Superadmin can unlock it sooner with a recorded reason.
- Sign-in issues a JWT (30 minutes, renewed while active, 8 hours at most). The portal signs out after 15 idle minutes. Changing or resetting a password ends every earlier session.
- Account status and role are checked on every request.
- New users and reset passwords must be changed at the next sign-in. Reset links work once and expire after 30 minutes.

## PostgreSQL accounts

`database/password_policy` applies the same password rules to PostgreSQL accounts. See [PASSWORD-POLICY.md](PASSWORD-POLICY.md).

Every connection is encrypted with TLS, and customer names and phones, the warehouse and backups are encrypted at rest. See [ENCRYPTION.md](ENCRYPTION.md).

## Roles

| Capability | Superadmin | Admin | Loan Officer | Credit Manager | Loan Operations | Analyst | Demo |
|---|---|---|---|---|---|---|---|
| View loans | Yes | Yes | Yes | Yes | Yes | Phone masked | Phone masked |
| Submit applications | Yes | Yes | Yes | | | | Yes |
| Request amendment or deletion | Yes | Yes | Yes | | | | |
| Cancel | Yes | Yes | Yes | | | | |
| Approve or reject | Not own | Not own | | Not own | | | |
| Disburse | Not own approval | Not own approval | | | Not own approval | | |
| Portfolio analytics | Yes | Yes | | Yes | | Yes | |
| Update reporting data | Yes | Yes | | | | | |
| CDC Control Room | Yes | Yes | | | | | Status and live demo only |
| Restart failed CDC connector | Yes | | | | | | |
| Users, change approvals, audit | Yes | Yes | | | | | |
| Custom roles, unlock accounts | Yes | | | | | | |

Superadmins can also create custom roles for loans, customers (phone visibility) and analytics. Administration and reporting updates always need a built-in role. Keep at least two Superadmins so one can unlock the other.

Lending controls are in `app/loan_policy.py` and described in the [SOP](SOP-LOAN-PROCESSING.md).

## Maker-checker and audit

- Loan amendments and deletions, and changes to users, take effect only after a different administrator approves them. Unlocking is immediate because it changes no credential or access.
- Captured events contain customer data. Only Administrators can open them, and each opening is recorded.
- Admin and Superadmin are alerted in the portal to what every other user does: changes, refused or failed actions, sign-ins and sign-outs, failed sign-ins and password resets. Page views are optional. Alerts are read from the audit tables; `app_alert_reads` keeps only how far each administrator has read.
- `app_loan_workflow`, `app_auth_audit` and `app_activity_audit` are append-only. The database owner could still disable the triggers, so ship audit data elsewhere in production.

## User API

| Call | Purpose |
|---|---|
| `POST /api/auth/login` | Sign in; send `Authorization: Bearer <token>` afterwards |
| `GET /api/auth/me` | Current identity |
| `POST /api/admin/users` | Create a user: `username`, `email`, `password`, `role` |
| `PATCH /api/admin/users/{id}` | Request a change (202). Needs `reason` and `username`, `email`, `role`, `is_active`, or `password` alone |
| `DELETE /api/admin/users/{id}` | Request deletion (202). Needs `reason` |
| `POST /api/admin/users/{id}/unlock` | Unlock now (Superadmin). Needs `reason` |
| `POST /api/admin/privileged-approvals/{id}/review` | `decision`: `APPROVE` or `REJECT` with `comment` |

## Secrets

- Keep secrets only in `.env` and `cdc/connect/connector-secrets.properties`. Both are excluded from Git and Docker images.
- Rotate any password that has been shared, pasted or stored in plain text: PostgreSQL, Debezium, ClickHouse, the demo role and portal accounts.

## Network

Kafka, Kafka Connect, Kafka UI and Mailpit have no sign-in, and Mailpit shows password reset links. Compose publishes them and ClickHouse on 127.0.0.1 only. Set `BIND_ADDRESS=0.0.0.0` only on a trusted private network.

## Before production

- TLS in front of the portal, multi-factor authentication, single sign-on
- Rate limiting and alerts for failed sign-ins
- Least-privilege database accounts; personal data encrypted at rest
- Pinned image versions (ClickHouse and Mailpit use `latest`), non-root containers
- Automated tests in CI, consumer lag metrics, dead-letter handling
- Restore drills for PostgreSQL, Kafka and ClickHouse
- Multi-broker Kafka
