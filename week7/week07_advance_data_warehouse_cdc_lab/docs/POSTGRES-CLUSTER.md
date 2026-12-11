# PostgreSQL Cluster

One primary (master) and two standbys (slaves). The cluster is its own Compose project, `dlp-postgres`, run from `C:\DataEngineering\postgres-cluster` (its `compose.yaml` and `.env`) with the overlays in `database/`. Run every command in PowerShell from the project root.

```text
 Portal, Airflow, Debezium, DBeaver
                |
                v
      dlp-postgres-primary  (primary, port 5432)
          |                     |
          v                     v
 dlp-postgres-standby1   dlp-postgres-standby2
 port 5433, read only    port 5434, read only
```

Clients connect to the network name `postgres` on the network `dlp-database`; it always belongs to the primary. For existing clients the primary also answers as `postgres-lab` on the network `postgres-db_default`, which Airflow uses.

A commit is confirmed to the application only after **at least one standby** (automatic mode: every healthy standby) has also written it to disk. If the primary is lost, every confirmed commit exists on a standby.

## 1. What it protects against

| Event | Protected |
|---|---|
| Primary crashes, or its data is damaged or deleted | Yes: no confirmed data is lost |
| One standby fails | Yes: work continues. CDC waits until it returns or is rebuilt, then catches up |
| Both standbys fail | Automatic mode: the primary continues alone. Manual mode: **writes wait** until one returns |
| Someone deletes rows or drops a table | **No**: the change is copied to the standbys. Use backups |
| The computer, its disk or Docker's data is lost | **No**: all three copies are on one disk. Needs a standby on another machine, or backups stored elsewhere |

In manual mode a person starts the failover. In **automatic mode** (section 2) the cluster keeps working by itself while any node holding all data is left.

## 2. Automatic mode

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\database\cluster\cluster.ps1 -Action auto
```

A watchdog runs as a Windows scheduled task (`DlpPostgresWatchdog`) while you are signed in, checks every few seconds and acts:

| Event | What it does |
|---|---|
| A standby stops | Commits stop waiting for it; it is started, or copied again after two minutes |
| Both standbys stop | The primary continues alone; both are started |
| The primary stops | It is started again: the fastest way, and nothing is lost |
| The primary cannot start, or its data is damaged | A standby is promoted and the lost node is copied again |
| The primary and one standby are lost together | The other standby is promoted |
| CDC failed | Its connector is restarted |

**All healthy standbys confirm every commit**, so any one of them can take over. The list of standbys that hold everything is in `postgres-cluster\cluster-state.json`; only those are promoted.

Limits:

- **While one node is alone, its data has no second copy.** If its data is then destroyed too, the old standbys are *not* promoted, because confirmed data would be lost without anyone knowing. Use `-Action failover -AllowDataLoss` only when the data cannot be recovered.
- Work pauses during a switch: see the results in section 5. A save that is running at that moment fails and must be repeated.
- A frozen (not stopped) standby holds saves for about 40 seconds until it is dropped.
- Nothing runs before you sign in to Windows, or while the computer sleeps.
- **Before maintenance run `-Action pause`, then `-Action resume`.** Otherwise a node you stop is started again.
- The watchdog signs in as `replicator`, which is not an administrator but can copy all data, and it changes `postgres-cluster\.env`.
- Each copy uses a new volume. Remove old ones now and then: compare `docker volume ls` with the three names in `.env`.
- Log: `postgres-cluster\cluster-watchdog.log`. Back to manual: `-Action manual`.

## 3. Operations

```powershell
$c = '.\database\cluster\cluster.ps1'
powershell -NoProfile -ExecutionPolicy Bypass -File $c -Action status
```

Every action asks for the `postgres` password and does not store it.

| Task | Action |
|---|---|
| Set up | `-Action enable` |
| Show nodes, delay and problems | `-Action status` |
| Check that data reaches both standbys | `-Action test` |
| Make a standby the primary | `-Action failover` |
| Copy a standby again | `-Action rebuild -Node standby1` |
| Stop or resume waiting for standbys | `-Action mode -Mode async` or `sync` |
| Prepare CDC for failover, or restart it when it failed | `-Action slots` |
| Automatic mode on, off | `-Action auto`, `-Action manual` |
| Hold the watchdog for maintenance | `-Action pause`, `-Action resume` |
| Back to one server | `-Action disable` (manual mode) |

### First setup

1. Check that no Airflow job is running. The server restarts once, for about a minute.
2. Run `-Action enable`. It backs up every database, creates the `replicator` account, restarts the server, copies both standbys, updates the Debezium connector and turns on confirmed commits. If a step fails it goes back to the single server.
3. Wait about five minutes, then run `-Action test`.

### The primary failed (manual mode)

1. If `docker start dlp-postgres-primary` brings it back, stop here: that loses nothing.
2. Run `-Action failover`. It stops the old primary, picks the standby with the most data and promotes it. Applications reconnect by themselves: the name and port do not change.
3. Run the `rebuild` command it shows. Until then only one standby is left: CDC waits, and if that standby stops, writes wait too.
4. Run `-Action test`. Check the portal, the CDC Control Room and Airflow.

A planned switch is refused until the CDC position is copied to the standbys. If the primary dies before that, CDC reads its tables again after the failover, so no row is missed, but deletes made in between do not reach the warehouse as CDC events.

Failover is refused when the primary is dead and only one standby can be read, because the missing one may hold the last commits. Use `-AllowDataLoss` only when neither the other standby nor the primary can be recovered.

### Writes are waiting (manual mode)

Both standbys are down. Start one: `docker start dlp-postgres-standby1`. If none can start, `-Action mode -Mode async` lets work continue **without protection**; rebuild a standby, then `-Action mode -Mode sync`.

### Monthly drill

On a quiet day, run `-Action failover` while the primary is running (a planned switch), then `rebuild` and `test`. A recovery that is never practised should not be relied on.

## 4. Notes

- **Never edit the volume names in `postgres-cluster\.env`.** `PRIMARY_VOLUME` says which copy is the current one and changes after a failover. A wrong name is refused and never starts an empty server.
- **Volumes are never deleted by the script.** After a failover the old primary stays in its volume. When you are sure it is not needed: `docker volume ls`, then `docker volume rm <name>`.
- **The `.env` file now holds the replication password.** Keep it private. `disable` then `enable` creates a new one.
- **Do not run `docker image prune -a` on the server image.** `dlp-postgres:17` exists only on this computer. `enable` and `apply.ps1` rebuild it.
- **The standbys can be read** on ports 5433 and 5434, with the same accounts. Useful for reports.
- **Server settings (`ALTER SYSTEM`, `pg_hba.conf`) are not replicated.** Change them on all three nodes, or rebuild the standbys. The script does this for the commit mode.
- **The list of old passwords is not replicated** (it is a file). After a failover, passwords used since the last `rebuild` may be accepted again. Passwords themselves, expiry and rules are replicated. Locks are kept in memory, per node.
- **Password rules stay in `compose.policy.yaml`.** `replicator` is in the list of accounts that are never locked, because a locked `replicator` would stop all writes.
- **Commits are slightly slower**, because each waits for a standby.
- **A standby that stays off makes the primary keep up to 20 GB of changes.** Beyond that it must be rebuilt. The same limit applies to a stopped Debezium.
- **CDC survives a failover** because Debezium's slot is copied to the standbys. A one-minute `pg_cron` message (`cdc-heartbeat-loan_oltp`) keeps the slot moving when nothing changes; Debezium publishes no event for it, only two small records a minute in the transaction topic.
- **After a failover CDC may send some events twice.** The warehouse removes duplicates by key.
- **Local replication connections now need a password.** Before, anyone inside the container could copy the server.

## 5. Testing

`-Action test` is safe at any time: it creates one temporary table and removes it.

Tested on 1 December 2026 on a separate copy with the same image, Kafka and Debezium, while rows were written continuously. Only rows whose commit was confirmed are counted.

| Test | Result |
|---|---|
| Primary killed, then failover | No confirmed row lost (4,095), writes resumed, 47 seconds for the failover |
| Planned switch | No confirmed row lost (3,509) |
| Every row reached Kafka after both | Yes |
| Standby frozen after a failover | Nothing confirmed until it returned |
| One standby down | Writes continue |
| Both standbys down | Writes wait, reads work |
| Failover with the primary and one standby dead | Refused |
| Wrong or empty volume | Refused, server untouched |
| All containers killed and started | Cluster returns |

Automatic mode, nobody intervening, rows written continuously (93,079 confirmed, none lost, all in Kafka):

| Failure | Saving works again after |
|---|---|
| Standby stopped or killed | 5 to 15 seconds |
| Standby frozen | 40 seconds |
| Both standbys killed | 7 seconds |
| Primary stopped, killed or frozen | 5 to 16 seconds |
| Primary container deleted | 15 seconds |
| Primary data destroyed | 34 to 54 seconds, another node promoted |
| Primary destroyed and a standby deleted together | 41 seconds, the last node promoted |
| Primary destroyed while alone | Stays down: an old standby is not promoted |

Not tested: losing the computer or disk (not protected), and Airflow jobs during a switch.

## 6. Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| Portal hangs when saving | No standby is connected | See "Writes are waiting" |
| `standby is not connected` | Stopped, or too far behind | `docker start`, then `rebuild` |
| `Not a standby copy` in a standby's log | It waits for a rebuild after a failover | `-Action rebuild -Node ...` |
| `The volume holds no primary data` | Wrong `PRIMARY_VOLUME` | Restore it in `postgres-cluster\.env` |
| `Slot is not yet copied` | The slot has not moved yet | Wait five minutes, then `-Action slots` |
| `external volume not found` | A volume was deleted or misspelled | Correct `.env`, or `rebuild` that standby |
| `No such image: dlp-postgres:17` | Image was cleaned up | `docker build -t dlp-postgres:17 database\password_policy` |
| CDC has failed, for example after a refused failover | It tried to connect while the primary was down | `-Action slots` |
| CDC runs but nothing arrives | It waits for a standby that is down | Start or `rebuild` that standby |
