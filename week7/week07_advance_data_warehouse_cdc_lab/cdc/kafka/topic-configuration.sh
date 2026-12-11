#!/usr/bin/env bash
set -euo pipefail
BOOTSTRAP="${BOOTSTRAP_SERVERS:-kafka:9092}"
# Kafka accepts TLS only; the client settings are mounted into the broker container.
TLS=(--command-config /opt/dlp/kafka-tls/client-ssl.properties)
for topic in \
  loan_oltp.public.customers \
  loan_oltp.public.loan_products \
  loan_oltp.public.loan_applications \
  loan_oltp.public.loan_status_history \
  loan_oltp.public.cdc_demo_events; do
  /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server "$BOOTSTRAP" "${TLS[@]}" \
    --create --if-not-exists \
    --topic "$topic" \
    --partitions 3 \
    --replication-factor 1
 done
/opt/kafka/bin/kafka-topics.sh --bootstrap-server "$BOOTSTRAP" "${TLS[@]}" --list
