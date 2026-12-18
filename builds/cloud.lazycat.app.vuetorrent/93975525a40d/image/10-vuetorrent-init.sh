#!/usr/bin/with-contenv bash
set -euo pipefail

CONF_DIR="/config/qBittorrent"
CONF_FILE="${CONF_DIR}/qBittorrent.conf"

mkdir -p "${CONF_DIR}"
if [ ! -f "${CONF_FILE}" ] && [ -f /defaults/qBittorrent.conf ]; then
  cp /defaults/qBittorrent.conf "${CONF_FILE}"
fi
mkdir -p /downloads/incomplete 2>/dev/null || true

/usr/bin/python3 - "${CONF_FILE}" <<'PY'
import base64
import hashlib
import os
import sys

conf_path = sys.argv[1]
if os.path.exists(conf_path):
    with open(conf_path, "r", encoding="utf-8", errors="surrogateescape") as f:
        lines = f.read().splitlines()
else:
    lines = []

init_pw = os.environ.get("QBT_INIT_PASSWORD", "").strip()

def make_pbkdf2_value(pw: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha512", pw.encode("utf-8"), salt, 100000, 64)
    b64_salt = base64.b64encode(salt).decode("ascii")
    b64_digest = base64.b64encode(digest).decode("ascii")
    return f'"@ByteArray({b64_salt}:{b64_digest})"'

# Parse INI lines preserving sections, comments, and exact @Variant escapes.
sections = []
current_name = None
current_lines = []
for line in lines:
    stripped = line.strip()
    if stripped.startswith("[") and stripped.endswith("]") and "=" not in stripped:
        sections.append([current_name, current_lines])
        current_name = stripped[1:-1]
        current_lines = []
    else:
        current_lines.append(line)
sections.append([current_name, current_lines])

section_names = {name for name, _ in sections if name is not None}
has_password = any(
    line.split("=", 1)[0].strip() in ("Password_PBKDF2", "WebUI\\Password_PBKDF2")
    and line.split("=", 1)[1].strip() != ""
    for _, sec_lines in sections
    for line in sec_lines
    if "=" in line and not line.strip().startswith("#") and not line.strip().startswith(";")
)

def upsert(sec_name: str, kv: dict):
    target = None
    for sec in sections:
        if sec[0] == sec_name:
            target = sec
            break
    if target is None:
        target = [sec_name, []]
        sections.append(target)
    seen = set()
    new_lines = []
    for line in target[1]:
        if "=" in line and not line.strip().startswith("#") and not line.strip().startswith(";"):
            k = line.split("=", 1)[0].strip()
            if k in kv:
                if k not in seen:
                    new_lines.append(f"{k}={kv[k]}")
                    seen.add(k)
                continue
        new_lines.append(line)
    for k, v in kv.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")
    target[1] = new_lines

def get_val(sec_name: str, key: str) -> str:
    for name, sec_lines in sections:
        if name == sec_name:
            for line in sec_lines:
                if "=" in line and not line.strip().startswith("#") and not line.strip().startswith(";"):
                    k, v = line.split("=", 1)
                    if k.strip() == key:
                        return v.strip()
    return ""

if "WebUI" in section_names:
    webui_updates = {
        "Address": "*",
        "AlternativeUIEnabled": "true",
        "HostHeaderValidation": "false",
        "RootFolder": "/vuetorrent",
        "ServerDomains": "*",
    }
    if not has_password and init_pw:
        webui_updates["Password_PBKDF2"] = make_pbkdf2_value(init_pw)
    upsert("WebUI", webui_updates)

    if "BitTorrent" in section_names:
        bt_updates = {}
        cur_save = get_val("BitTorrent", "Session\\DefaultSavePath")
        cur_temp = get_val("BitTorrent", "Session\\TempPath")
        if not cur_save.startswith("/downloads"):
            bt_updates["Session\\DefaultSavePath"] = "/downloads/"
        if not cur_temp.startswith("/downloads"):
            bt_updates["Session\\TempPath"] = "/downloads/incomplete/"
        if bt_updates:
            upsert("BitTorrent", bt_updates)
else:
    pref_updates = {
        "WebUI\\Address": "*",
        "WebUI\\AlternativeUIEnabled": "true",
        "WebUI\\HostHeaderValidation": "false",
        "WebUI\\RootFolder": "/vuetorrent",
        "WebUI\\ServerDomains": "*",
    }
    cur_save = get_val("Preferences", "Downloads\\SavePath")
    cur_temp = get_val("Preferences", "Downloads\\TempPath")
    if not cur_save.startswith("/downloads"):
        pref_updates["Downloads\\SavePath"] = "/downloads/"
    if not cur_temp.startswith("/downloads"):
        pref_updates["Downloads\\TempPath"] = "/downloads/incomplete/"
    if not has_password and init_pw:
        pref_updates["WebUI\\Password_PBKDF2"] = make_pbkdf2_value(init_pw)
    upsert("Preferences", pref_updates)

out_lines = []
for idx, (name, sec_lines) in enumerate(sections):
    if name is not None:
        if out_lines and out_lines[-1] != "":
            out_lines.append("")
        out_lines.append(f"[{name}]")
    out_lines.extend(sec_lines)

tmp_path = conf_path + ".tmp"
with open(tmp_path, "w", encoding="utf-8", errors="surrogateescape") as f:
    f.write("\n".join(out_lines).rstrip("\n") + "\n")
os.replace(tmp_path, conf_path)
PY
