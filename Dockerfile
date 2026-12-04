FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS builder

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src/ src/
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.15-slim-bookworm

COPY --from=builder /app/.venv /app/.venv
COPY planka_users.json /app/planka_users.json
COPY redmine_users.json /app/redmine_users.json
COPY Intersec_CA.crt /usr/local/share/ca-certificates/Intersec_CA.crt
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV PATH="/app/.venv/bin:$PATH"
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
ENV PLANKA_USERS_FILE=/app/planka_users.json
ENV REDMINE_USERS_FILE=/app/redmine_users.json

ENTRYPOINT ["hermes"]
