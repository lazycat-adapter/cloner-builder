# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS web-static

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    NEXT_OUTPUT=export \
    AGENTS_ANYWHERE_API=

WORKDIR /app/web-next

COPY web-next/package.json web-next/.yarnrc.yml ./
RUN corepack enable && YARN_ENABLE_IMMUTABLE_INSTALLS=false yarn install

COPY web-next ./
RUN yarn build


FROM python:3.12-slim AS server

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PYTHONPATH=/app/server \
    AGENT_SERVER_HOST=0.0.0.0 \
    AGENT_SERVER_PORT=8000 \
    AGENT_SERVER_STATIC_DIR=/app/web-static

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

COPY server/pyproject.toml ./server/
RUN cd server && uv sync --no-dev --no-install-project

COPY server ./server
COPY --from=web-static /app/web-next/out ./web-static

RUN cat <<'EOF' > /app/lzc-entrypoint.sh
#!/bin/sh
set -eu

DB_HOST="${AA_DB_HOST:-postgres}"
DB_PORT="${AA_DB_PORT:-5432}"
REDIS_HOST="${AA_REDIS_HOST:-redis}"
REDIS_PORT="${AA_REDIS_PORT:-6379}"
TOKEN_FILE="${AA_SETUP_TOKEN_FILE:-/data/.setup-token.txt}"

/opt/venv/bin/python - "$DB_HOST" "$DB_PORT" "$REDIS_HOST" "$REDIS_PORT" <<'PY'
import socket, sys, time
targets = [(sys.argv[1], int(sys.argv[2])), (sys.argv[3], int(sys.argv[4]))]
deadline = time.monotonic() + 90.0
for host, port in targets:
    while True:
        try:
            with socket.create_connection((host, port), timeout=2):
                break
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise SystemExit(f"Timed out waiting for {host}:{port}: {exc}")
            time.sleep(1)
PY

mkdir -p /data/agent-server.files
cd /app/server
/opt/venv/bin/python -m agent_server.infra.db.migrations upgrade

HAS_USERS=$(/opt/venv/bin/python - <<'PY'
import asyncio, os
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

async def main():
    engine = create_async_engine(os.environ["AGENT_SERVER_DB_URL"])
    try:
        async with engine.connect() as conn:
            row = (await conn.execute(text("SELECT count(*) FROM users"))).scalar_one()
            print(1 if int(row or 0) > 0 else 0)
    finally:
        await engine.dispose()

try:
    asyncio.run(main())
except Exception:
    print(0)
PY
)
if [ "${HAS_USERS:-0}" = "1" ]; then
    rm -f "$TOKEN_FILE"
fi

exec /opt/venv/bin/python -u - "$TOKEN_FILE" <<'PY'
import os, re, signal, subprocess, sys
token_file = sys.argv[1]
proc = subprocess.Popen(
    ["/opt/venv/bin/python", "-m", "agent_server.main"],
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    bufsize=1,
)
def forward(signum, _frame):
    if proc.poll() is None:
        proc.send_signal(signum)
signal.signal(signal.SIGTERM, forward)
signal.signal(signal.SIGINT, forward)
pattern = re.compile(r"setup-token:\s*(\S+)")
try:
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        match = pattern.search(line)
        if match:
            token = match.group(1).strip()
            if token:
                tmp = token_file + ".tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(token + "\n")
                os.replace(tmp, token_file)
except KeyboardInterrupt:
    proc.terminate()
finally:
    sys.exit(proc.wait())
PY
EOF
RUN chmod 0755 /app/lzc-entrypoint.sh && mkdir -p /data

VOLUME ["/data"]
EXPOSE 8000
WORKDIR /app/server
ENTRYPOINT ["/app/lzc-entrypoint.sh"]