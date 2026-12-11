#!/usr/bin/env bash
# Moves warehouse data written before encryption onto ClickHouse's encrypted disk
# and checks that nothing is left on the unencrypted disk. Safe to run again.
set -euo pipefail

CONTAINER="${1:-dlp-clickhouse}"
DATABASE="${2:-loan_dw}"

stop_err() { echo -e "\033[0;31mSTOPPED: $1\033[0m" >&2; exit 1; }

ch_query() {
  printf '%s\n' "$1" | docker exec -i "$CONTAINER" sh -c 'clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" --format TSV'
}

ENC_COUNT="$(ch_query "SELECT count() FROM system.disks WHERE name = 'encrypted_disk'")"
[[ "$ENC_COUNT" == "1" ]] || stop_err "The encrypted disk is not configured. Start ClickHouse with docker compose up -d clickhouse."

MOVED=0
while IFS=$'\t' read -r table part; do
  [[ -n "${table:-}" && -n "${part:-}" ]] || continue
  ch_query "ALTER TABLE \`$DATABASE\`.\`$table\` MOVE PART '$part' TO DISK 'encrypted_disk'" >/dev/null
  MOVED=$((MOVED + 1))
done < <(ch_query "SELECT table, name FROM system.parts WHERE database = '$DATABASE' AND active AND disk_name = 'default' ORDER BY table, name")

LEFT="$(ch_query "SELECT count() FROM system.parts WHERE database = '$DATABASE' AND active AND disk_name != 'encrypted_disk'")"
POLICIES="$(ch_query "SELECT countIf(storage_policy != 'encrypted') FROM system.tables WHERE database = '$DATABASE' AND engine LIKE '%MergeTree'")"

if [[ "$LEFT" != "0" || "$POLICIES" != "0" ]]; then
  stop_err "$LEFT parts are not encrypted; $POLICIES tables do not use the encrypted policy."
fi

echo -e "\033[0;32mMoved $MOVED parts. All warehouse data is on the encrypted disk.\033[0m"
echo "Old copies are deleted by ClickHouse within about 10 minutes."
