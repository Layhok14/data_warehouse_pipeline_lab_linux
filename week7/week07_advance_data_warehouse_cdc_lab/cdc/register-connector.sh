#!/usr/bin/env bash
# Registers or updates the Debezium PostgreSQL source connector.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE_URL="${CONNECT_URL:-http://localhost:8083}"
CONFIG_PATH="$SCRIPT_DIR/connect/register-connectors/postgres-source.json"

NAME="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$CONFIG_PATH")"
CONFIG_JSON="$(python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))["config"]))' "$CONFIG_PATH")"

HTTP_CODE="$(curl -s -o /tmp/dlp_connect_resp.json -w '%{http_code}' \
  -X PUT -H 'Content-Type: application/json' \
  --data "$CONFIG_JSON" \
  "$BASE_URL/connectors/$NAME/config")"

if [[ "$HTTP_CODE" -ge 200 && "$HTTP_CODE" -lt 300 ]]; then
  echo "Updated connector $NAME"
elif [[ "$HTTP_CODE" == "404" ]]; then
  curl -fsS -X POST -H 'Content-Type: application/json' \
    --data @"$CONFIG_PATH" \
    "$BASE_URL/connectors" >/dev/null
  echo "Created connector $NAME"
else
  echo "Failed to register connector $NAME (HTTP $HTTP_CODE):" >&2
  cat /tmp/dlp_connect_resp.json >&2
  exit 1
fi
rm -f /tmp/dlp_connect_resp.json
