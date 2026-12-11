# Demo Guide

A 15-minute walkthrough of Digital Loan Portal for investors, partners and customers. It uses synthetic customer data.

## Before the demo

| Check | How |
|---|---|
| Everything is running | `docker compose ps` and `docker ps --filter name=dlp-postgres`: all `Up` |
| Portal opens without a certificate warning | https://localhost:8443 (trust the local CA once: [ENCRYPTION.md](ENCRYPTION.md), setup step 5) |
| Cluster is healthy | `database\cluster\cluster.ps1 -Action status` shows `No problems.` |
| Demo accounts | One Loan Officer, one Credit Manager, one Loan Operations user and one Administrator, each with a known password. Sign in once with each, so no first sign-in password change interrupts the demo |
| Clean slate (optional) | Few or no applications, so new ones stand out |

Use two browser windows (one normal, one private) to switch roles without signing out.

## 1. The loan journey (5 minutes)

1. **Loan Officer** submits an application in **New Application**: a new customer, a product and an amount above USD 50,000.
   *Point out:* validation, duplicate protection, and that the customer's name and phone are encrypted before they reach the database.
2. In **Manage Loans**, open the application: status, history and the actions this role may take.
   *Point out:* the officer cannot approve their own application; the button explains why.
3. **Credit Manager** gives the first approval. Because the amount is above the threshold, a second, different approver is required.
   *Point out:* dual control is enforced by the system, not by policy documents.
4. **Administrator** gives the second approval; **Loan Operations** disburses.
   *Point out:* nobody can disburse a loan they approved. Every step is in the history with who, when and why.

## 2. Control and oversight (3 minutes)

1. **Administrator**, the bell icon: alerts about what each user just did, including failed sign-ins.
2. **Administration**, **Activity**: the complete, append-only audit trail; export it to CSV.
3. **Loan Officer** requests a change to the customer's phone. **Administrator**, **Approvals**: the change shows before and after and waits for approval.
   *Point out:* records cannot be changed or deleted silently.

## 3. Real-time data platform (4 minutes)

1. **Portfolio Analytics**: volumes, approval rates and trends, read from the ClickHouse warehouse.
2. **CDC Control Room**, **Overview**: the five pipeline stages and the changes captured per minute.
3. **CDC Control Room**, **Live demo**: insert a record and watch it travel from PostgreSQL through Kafka into the warehouse, usually in under a second.
   *Point out:* every change in the bank's system reaches reporting in real time, without batch jobs on the core database.

## 4. Resilience and security (3 minutes)

1. Run `database\cluster\cluster.ps1 -Action status`: one primary, two standbys, each commit confirmed by a standby.
2. With automatic mode on, stop the primary in Docker Desktop; the portal keeps working after a short pause and the cluster repairs itself. (Practise this first; see [POSTGRES-CLUSTER.md](POSTGRES-CLUSTER.md).)
3. Explain the security baseline:
   - TLS on every connection, and plain-text connections refused
   - customer fields, the warehouse disk and backups encrypted at rest
   - password policy, account lockout and session limits for staff and database accounts alike

## Questions to expect

| Question | Answer |
|---|---|
| Is it production-ready? | Release 1.0 is a hardened baseline. Before production: independent penetration test, standbys on separate servers, offsite backups and a key-management service. See [SECURITY.md](SECURITY.md) |
| How does it scale? | PostgreSQL handles transactions; ClickHouse handles analytics independently, fed by CDC, so reporting load never slows lending |
| What if a server fails? | Automatic failover with no loss of confirmed data; tested with 93,079 confirmed rows and zero lost |
| Can it integrate with a core banking system? | Changes are published as events on Kafka, the standard integration point |
