# Digital Loan Portal: Kafka to ClickHouse CDC consumer.
FROM python:3.12-slim

ARG VERSION=1.0.0
LABEL org.opencontainers.image.title="DLP CDC consumer" \
      org.opencontainers.image.description="Lands Debezium change events in the ClickHouse warehouse" \
      org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DLP_VERSION=${VERSION}

WORKDIR /opt/cdc-consumer

COPY cdc/consumer/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin dlp

COPY cdc/consumer/consumer.py ./consumer.py

USER dlp

CMD ["python", "consumer.py"]
