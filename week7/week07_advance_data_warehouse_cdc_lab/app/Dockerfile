# Digital Loan Portal: web portal, API and ETL.
FROM python:3.12-slim

ARG VERSION=1.0.0
LABEL org.opencontainers.image.title="Digital Loan Portal" \
      org.opencontainers.image.description="Loan origination portal, API and warehouse ETL" \
      org.opencontainers.image.version="${VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DLP_VERSION=${VERSION}

WORKDIR /app

COPY app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin dlp

COPY app/ ./
COPY etl/ ./etl/

# The application runs without root rights.
USER dlp

EXPOSE 8000 8443

# HTTPS on 8443 when PORTAL_TLS_CERT and PORTAL_TLS_KEY are set; see serve.py.
CMD ["python", "serve.py"]
