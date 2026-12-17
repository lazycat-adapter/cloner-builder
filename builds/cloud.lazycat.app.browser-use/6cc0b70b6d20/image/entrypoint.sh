#!/usr/bin/env bash
set -euo pipefail

export DATA_DIR="${DATA_DIR:-/data}"
export DISPLAY="${DISPLAY:-:99}"
export IN_DOCKER=True
export ANONYMIZED_TELEMETRY="${ANONYMIZED_TELEMETRY:-false}"

mkdir -p \
  "${DATA_DIR}" \
  "${DATA_DIR}/chrome_profile" \
  "${DATA_DIR}/workspace/downloads" \
  "${DATA_DIR}/workspace/uploads" \
  /tmp/.X11-unix

chmod 1777 /tmp/.X11-unix || true
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
rm -f \
  "${DATA_DIR}/chrome_profile/SingletonLock" \
  "${DATA_DIR}/chrome_profile/SingletonCookie" \
  "${DATA_DIR}/chrome_profile/SingletonSocket"

Xvfb "${DISPLAY}" -screen 0 1440x900x24 -ac +extension GLX +render -noreset >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!

for _ in $(seq 1 50); do
  if [ -S /tmp/.X11-unix/X99 ] && kill -0 "${XVFB_PID}" 2>/dev/null; then
    break
  fi
  sleep 0.2
done

if [ ! -S /tmp/.X11-unix/X99 ]; then
  echo "Xvfb failed to start on ${DISPLAY}" >&2
  cat /tmp/xvfb.log >&2 || true
  exit 1
fi

fluxbox >/tmp/fluxbox.log 2>&1 &
x11vnc -display "${DISPLAY}" -forever -shared -rfbport 5900 -nopw -listen 127.0.0.1 -quiet >/tmp/x11vnc.log 2>&1 &
websockify --web=/usr/share/novnc 0.0.0.0:6080 127.0.0.1:5900 >/tmp/websockify.log 2>&1 &

exec /app/.venv/bin/uvicorn server:app --app-dir /opt/browser-use-webui --host 0.0.0.0 --port 8000
