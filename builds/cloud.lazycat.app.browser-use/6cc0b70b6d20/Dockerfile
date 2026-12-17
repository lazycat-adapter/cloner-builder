# syntax=docker/dockerfile:1
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV TZ=UTC \
    LANGUAGE=en_US:en \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    DEBIAN_FRONTEND=noninteractive \
    PYTHONIOENCODING=UTF-8 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_CACHE_DIR=/root/.cache/uv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_PREFERENCE=only-system \
    IN_DOCKER=True \
    ANONYMIZED_TELEMETRY=false \
    BROWSER_USE_SETUP_LOGGING=true \
    CODE_DIR=/app \
    DATA_DIR=/data \
    DISPLAY=:99 \
    VENV_DIR=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.12.9@sha256:8b940d3a9d65bed080436972241af2e21c84b5e8c9193f7014ed71479ee795ff /uv /uvx /bin/

RUN apt-get update -qq && apt-get install -y --no-install-recommends \
    ca-certificates \
    chromium \
    curl \
    fluxbox \
    fonts-dejavu-core \
    fonts-freefont-ttf \
    fonts-liberation \
    fonts-noto-core \
    fonts-unifont \
    novnc \
    procps \
    tini \
    websockify \
    x11vnc \
    xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/chromium /usr/bin/chromium-browser \
    && ln -sf /usr/bin/chromium /app/chromium-browser

COPY pyproject.toml uv.lock* /app/

RUN uv venv /app/.venv \
    && uv sync --all-extras --no-dev --no-install-project

COPY . /app

RUN uv sync --all-extras --locked --no-dev \
    && uv pip install --python /app/.venv/bin/python "fastapi>=0.115,<1" "uvicorn[standard]>=0.32,<1" "python-multipart>=0.0.12,<1" \
    && python -c "import browser_use; print('browser-use ready')"

COPY .cloner-image/webui /opt/browser-use-webui
COPY .cloner-image/entrypoint.sh /usr/local/bin/browser-use-entrypoint.sh
RUN chmod 0755 /usr/local/bin/browser-use-entrypoint.sh \
    && mkdir -p /data/chrome_profile /data/workspace/downloads /data/workspace/uploads

EXPOSE 8000 6080

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/browser-use-entrypoint.sh"]