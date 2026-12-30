FROM node:22-bookworm-slim AS sdk
WORKDIR /app/sdk-bridge
COPY sdk-bridge/package.json sdk-bridge/package-lock.json ./
RUN npm ci --omit=dev

FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

ARG INSTALL_OCR=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libgomp1 \
        libstdc++6 \
        bubblewrap \
    && rm -rf /var/lib/apt/lists/*

COPY --from=sdk /usr/local/bin/node /usr/local/bin/node

WORKDIR /app

COPY pyproject.toml README.md rules.py config.yaml /app/
COPY src /app/src
COPY sdk-bridge/host.mjs sdk-bridge/package.json sdk-bridge/package-lock.json /app/sdk-bridge/
COPY --from=sdk /app/sdk-bridge/node_modules /app/sdk-bridge/node_modules

RUN if [ "$INSTALL_OCR" = "true" ]; then \
        pip install --no-cache-dir -e '.[ocr]' \
        && mkdir -p /app/.ocr-venv/bin \
        && ln -s /usr/local/bin/python /app/.ocr-venv/bin/python; \
    else \
        pip install --no-cache-dir -e .; \
    fi \
    && groupadd --gid 10001 mgiaudit \
    && useradd --system --uid 10001 --gid 10001 --create-home --home-dir /home/mgiaudit mgiaudit \
    && useradd --system --uid 10002 --gid 10001 --no-create-home --shell /usr/sbin/nologin sandboxworker \
    && mkdir -p /data /workspace /sandbox/jobs /sandbox/workspaces \
    && chown -R mgiaudit:mgiaudit /data /workspace /sandbox /home/mgiaudit

ENV MGIAUDIT_WEB_MODE=1 \
    MGIAUDIT_WEB_WORKSPACE=/workspace \
    MGIAUDIT_DESKTOP_HOME=/data \
    MGIAUDIT_SANDBOX_MODE=runner \
    MGIAUDIT_SANDBOX_JOBS=/sandbox/jobs \
    MGIAUDIT_SANDBOX_WORKSPACE_DIR=/sandbox/workspaces \
    MGIAUDIT_SANDBOX_APP_UID=10001 \
    MGIAUDIT_SANDBOX_APP_GID=10001 \
    MGIAUDIT_SANDBOX_WORKER_UID=10002 \
    MGIAUDIT_SANDBOX_WORKER_GID=10001 \
    MGIAUDIT_NODE_BIN=/usr/local/bin/node \
    PYTHONPATH=/app/src \
    MPLCONFIGDIR=/tmp/matplotlib

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

CMD ["mgiaudit-desktop", "--serve", "--host", "0.0.0.0", "--port", "8000"]
