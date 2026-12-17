import asyncio
import json
import logging
import os
import secrets
import signal
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")
os.environ.setdefault("IN_DOCKER", "True")

import browser_use
from browser_use import Agent, Browser, ChatAnthropic, ChatGoogle, ChatOpenAI

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONFIG_PATH = DATA_DIR / "config.json"
PROFILE_DIR = DATA_DIR / "chrome_profile"
WORKSPACE_DIR = DATA_DIR / "workspace"
DOWNLOADS_DIR = WORKSPACE_DIR / "downloads"
UPLOADS_DIR = WORKSPACE_DIR / "uploads"
STATIC_INDEX = Path(__file__).parent / "index.html"

for _d in (DATA_DIR, PROFILE_DIR, DOWNLOADS_DIR, UPLOADS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

TASK_LOCK = asyncio.Lock()
TASKS: dict[str, "TaskRecord"] = {}
MANUAL_BROWSER: subprocess.Popen[bytes] | None = None

app = FastAPI(title="Smart Browser (browser-use)")


@dataclass
class TaskRecord:
    id: str
    prompt: str
    status: str = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    result: str | None = None
    error: str | None = None
    steps: int = 0
    logs: list[str] = field(default_factory=list)
    subscribers: list[asyncio.Queue[dict[str, Any]]] = field(default_factory=list)
    async_task: asyncio.Task[Any] | None = None

    def push(self, event: str, payload: dict[str, Any]) -> None:
        item = {"event": event, "data": payload}
        for q in list(self.subscribers):
            q.put_nowait(item)

    def log(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        entry = f"[{stamp}] {line}"
        self.logs.append(entry)
        if len(self.logs) > 500:
            self.logs = self.logs[-500:]
        self.push("log", {"line": entry})

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "prompt": self.prompt,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
            "steps": self.steps,
            "logs": self.logs[-200:],
        }


class ConfigUpdate(BaseModel):
    provider: str = Field(default="openai_compatible", pattern="^(openai_compatible|anthropic|google)$")
    base_url: str = Field(default="", max_length=512)
    api_key: str = Field(default="", max_length=512)
    model: str = Field(default="deepseek-chat", max_length=256)
    headless: bool = False
    max_steps: int = Field(default=25, ge=1, le=200)
    mcp_token: str = Field(default="", max_length=256)


class TaskCreate(BaseModel):
    prompt: str = Field(min_length=1, max_length=16000)
    max_steps: int | None = Field(default=None, ge=1, le=200)


class BrowserOpenRequest(BaseModel):
    url: str = Field(default="https://example.com", max_length=2048)


def default_config() -> dict[str, Any]:
    token = os.environ.get("MCP_AUTH_TOKEN", "").strip() or secrets.token_hex(24)
    return {
        "provider": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "headless": False,
        "max_steps": 25,
        "mcp_token": token,
    }


def load_config() -> dict[str, Any]:
    cfg = default_config()
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for key in cfg:
                    if key in saved and saved[key] is not None:
                        cfg[key] = saved[key]
        except Exception:
            pass
    env_token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if env_token and not cfg.get("mcp_token"):
        cfg["mcp_token"] = env_token
    if not CONFIG_PATH.exists():
        save_config_raw(cfg)
    return cfg


def save_config_raw(cfg: dict[str, Any]) -> None:
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)


def mask_config(cfg: dict[str, Any]) -> dict[str, Any]:
    raw_key = str(cfg.get("api_key") or "")
    masked = ""
    if raw_key:
        masked = raw_key[:4] + "****" + raw_key[-4:] if len(raw_key) > 10 else "****"
    return {
        "provider": cfg.get("provider", "openai_compatible"),
        "base_url": cfg.get("base_url", ""),
        "api_key_set": bool(raw_key),
        "api_key_masked": masked,
        "model": cfg.get("model", "deepseek-chat"),
        "headless": bool(cfg.get("headless", False)),
        "max_steps": int(cfg.get("max_steps", 25)),
        "mcp_token": cfg.get("mcp_token", ""),
    }


def build_llm(cfg: dict[str, Any]) -> Any:
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise ValueError("请先在模型设置中填写并保存 API Key")
    provider = str(cfg.get("provider") or "openai_compatible").strip()
    model = str(cfg.get("model") or "").strip()
    if not model:
        raise ValueError("请先填写模型名称（如 deepseek-chat、gpt-4o）")
    base_url = str(cfg.get("base_url") or "").strip() or None
    if provider == "anthropic":
        return ChatAnthropic(model, api_key=api_key)
    if provider == "google":
        return ChatGoogle(model, api_key=api_key)
    return ChatOpenAI(model, api_key=api_key, base_url=base_url)


def close_manual_browser_sync() -> bool:
    global MANUAL_BROWSER
    proc = MANUAL_BROWSER
    MANUAL_BROWSER = None
    if proc is None or proc.poll() is not None:
        return False
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
    return True


class TaskLogHandler(logging.Handler):
    def __init__(self, record: TaskRecord) -> None:
        super().__init__(level=logging.INFO)
        self.record = record

    def emit(self, log_record: logging.LogRecord) -> None:
        try:
            if log_record.name.startswith(("browser_use", "browser_harness")):
                msg = log_record.getMessage()
                if msg:
                    self.record.log(msg[:600])
        except Exception:
            pass


async def execute_agent_task(rec: TaskRecord, max_steps_override: int | None = None) -> None:
    cfg = load_config()
    try:
        llm = build_llm(cfg)
    except Exception as exc:
        rec.status = "failed"
        rec.error = str(exc)
        rec.finished_at = time.time()
        rec.log(f"配置校验失败：{exc}")
        rec.push("done", rec.to_dict())
        return

    async with TASK_LOCK:
        if MANUAL_BROWSER is not None and MANUAL_BROWSER.poll() is None:
            rec.log("正在关闭手动接管浏览器以释放 Chromium Profile...")
            close_manual_browser_sync()
        rec.status = "running"
        rec.started_at = time.time()
        rec.log(f"开始执行任务，模型：{cfg.get('model')}（headless={cfg.get('headless')}）")
        rec.push("status", rec.to_dict())

        handler = TaskLogHandler(rec)
        root_logger = logging.getLogger("browser_use")
        root_logger.addHandler(handler)
        try:
            browser = Browser(
                "chromium",
                headless=bool(cfg.get("headless", False)),
                user_data_dir=str(PROFILE_DIR),
            )
            steps = max_steps_override or int(cfg.get("max_steps", 25))
            agent = Agent(
                rec.prompt,
                llm,
                browser=browser,
                workspace=str(WORKSPACE_DIR),
            )
            history = await agent.run(max_steps=steps)
            rec.steps = int(getattr(history, "steps", 0) or 0)
            final = history.final_result() if hasattr(history, "final_result") else None
            errs = history.errors() if hasattr(history, "errors") else []
            status = getattr(history, "status", "completed")
            if status == "completed":
                rec.status = "completed"
                rec.result = final or "(任务已结束，无文本输出)"
                rec.log(f"任务完成（steps={rec.steps}）")
            else:
                rec.status = "failed"
                partial = getattr(history, "partial", None)
                rec.error = "; ".join(errs) if errs else f"任务状态：{status}"
                if partial:
                    rec.result = str(partial)
                rec.log(f"任务未正常完成：{rec.error}")
        except asyncio.CancelledError:
            rec.status = "cancelled"
            rec.error = "任务已取消"
            rec.log("任务已被用户取消")
        except Exception as exc:
            rec.status = "failed"
            rec.error = str(exc)
            rec.log(f"执行异常：{exc}")
        finally:
            root_logger.removeHandler(handler)
            rec.finished_at = time.time()
            rec.push("done", rec.to_dict())


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def safe_child(base: Path, name: str) -> Path:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="无效的文件名")
    target = (base / name).resolve()
    if target.parent != base.resolve():
        raise HTTPException(status_code=400, detail="非法的路径访问")
    return target


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> JSONResponse:
    xvfb_ok = Path("/tmp/.X11-unix/X99").is_socket()
    vnc_ok = port_open(6080)
    manual_running = MANUAL_BROWSER is not None and MANUAL_BROWSER.poll() is None
    version = getattr(browser_use, "__version__", "1.0.12")
    return JSONResponse(
        {
            "status": "ok" if (xvfb_ok and vnc_ok) else "degraded",
            "xvfb": xvfb_ok,
            "novnc": vnc_ok,
            "busy": TASK_LOCK.locked(),
            "manual_browser": manual_running,
            "browser_use_version": str(version),
        }
    )


@app.get("/api/config")
async def get_config() -> JSONResponse:
    return JSONResponse(mask_config(load_config()))


@app.put("/api/config")
async def put_config(payload: ConfigUpdate) -> JSONResponse:
    cfg = load_config()
    cfg["provider"] = payload.provider
    cfg["base_url"] = payload.base_url.strip()
    if payload.api_key.strip():
        cfg["api_key"] = payload.api_key.strip()
    cfg["model"] = payload.model.strip() or cfg["model"]
    cfg["headless"] = payload.headless
    cfg["max_steps"] = payload.max_steps
    if payload.mcp_token.strip():
        cfg["mcp_token"] = payload.mcp_token.strip()
    save_config_raw(cfg)
    return JSONResponse(mask_config(cfg))


@app.get("/api/tasks")
async def list_tasks() -> JSONResponse:
    ordered = sorted(TASKS.values(), key=lambda t: t.created_at, reverse=True)[:30]
    return JSONResponse({"tasks": [t.to_dict() for t in ordered], "busy": TASK_LOCK.locked()})


@app.post("/api/tasks")
async def create_task(payload: TaskCreate) -> JSONResponse:
    cfg = load_config()
    if not str(cfg.get("api_key") or "").strip():
        raise HTTPException(status_code=400, detail="请先配置并保存大模型 API Key")
    rec = TaskRecord(id=uuid.uuid4().hex[:12], prompt=payload.prompt.strip())
    TASKS[rec.id] = rec
    rec.async_task = asyncio.create_task(execute_agent_task(rec, payload.max_steps))
    return JSONResponse(rec.to_dict(), status_code=201)


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> JSONResponse:
    rec = TASKS.get(task_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if rec.async_task and not rec.async_task.done():
        rec.async_task.cancel()
    return JSONResponse(rec.to_dict())


@app.get("/api/tasks/{task_id}/events")
async def stream_task(task_id: str) -> StreamingResponse:
    rec = TASKS.get(task_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rec.subscribers.append(q)

    async def gen():
        try:
            snap = json.dumps(rec.to_dict(), ensure_ascii=False)
            yield f"event: snapshot\ndata: {snap}\n\n"
            if rec.status in ("completed", "failed", "cancelled"):
                return
            while True:
                item = await q.get()
                body = json.dumps(item["data"], ensure_ascii=False)
                yield f"event: {item['event']}\ndata: {body}\n\n"
                if item["event"] == "done":
                    break
        finally:
            if q in rec.subscribers:
                rec.subscribers.remove(q)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/api/browser/open")
async def open_manual_browser(payload: BrowserOpenRequest) -> JSONResponse:
    global MANUAL_BROWSER
    parsed = urlparse(payload.url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="仅支持 http 或 https 网址")
    if TASK_LOCK.locked():
        raise HTTPException(status_code=409, detail="当前有 AI 浏览器任务正在运行，请等待完成或先取消")
    close_manual_browser_sync()
    env = os.environ.copy()
    env["DISPLAY"] = os.environ.get("DISPLAY", ":99")
    MANUAL_BROWSER = subprocess.Popen(
        [
            "/usr/bin/chromium",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            f"--user-data-dir={PROFILE_DIR}",
            "--window-size=1420,880",
            "--window-position=0,0",
            payload.url.strip(),
        ],
        env=env,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return JSONResponse({"opened": True, "url": payload.url.strip(), "pid": MANUAL_BROWSER.pid})


@app.post("/api/browser/close")
async def close_manual_browser() -> JSONResponse:
    closed = close_manual_browser_sync()
    return JSONResponse({"closed": closed})


@app.get("/api/downloads")
async def list_downloads() -> JSONResponse:
    files = []
    for p in sorted(DOWNLOADS_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file():
            st = p.stat()
            files.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime})
    uploads = []
    for p in sorted(UPLOADS_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.is_file():
            st = p.stat()
            uploads.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime})
    return JSONResponse({"downloads": files, "uploads": uploads})


@app.post("/api/uploads")
async def upload_workspace_file(file: UploadFile = File(...)) -> JSONResponse:
    name = os.path.basename(file.filename or "upload.bin")
    target = safe_child(UPLOADS_DIR, name)
    data = await file.read()
    target.write_bytes(data)
    return JSONResponse({"name": name, "size": len(data), "path": str(target)})


@app.get("/api/downloads/{name}")
async def download_file(name: str) -> FileResponse:
    target = safe_child(DOWNLOADS_DIR, name)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(target, filename=target.name)


@app.delete("/api/downloads/{name}")
async def delete_download_file(name: str) -> JSONResponse:
    target = safe_child(DOWNLOADS_DIR, name)
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    target.unlink()
    return JSONResponse({"deleted": True, "name": name})


def check_mcp_bearer(authorization: str | None) -> None:
    expected = str(load_config().get("mcp_token") or "").strip()
    if not expected:
        raise HTTPException(status_code=401, detail="MCP Token not configured")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[7:].strip()
    if not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=403, detail="Invalid MCP Bearer token")


@app.post("/mcp")
async def mcp_endpoint(request: Request, authorization: str | None = Header(default=None)) -> JSONResponse:
    check_mcp_bearer(authorization)
    body = await request.json()
    req_id = body.get("id")
    method = body.get("method", "")
    params = body.get("params") or {}

    if method == "notifications/initialized":
        return JSONResponse({}, status_code=202)
    if method == "ping":
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {}})
    if method == "initialize":
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "smart-browser-mcp", "version": str(getattr(browser_use, "__version__", "1.0.12"))},
                },
            }
        )
    if method == "tools/list":
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": [
                        {
                            "name": "run_browser_task",
                            "description": "Run an autonomous AI browser task inside the persistent LazyCat Chromium workspace.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "prompt": {"type": "string", "description": "Natural-language web task instruction."},
                                    "max_steps": {"type": "integer", "minimum": 1, "maximum": 100},
                                },
                                "required": ["prompt"],
                            },
                        },
                        {
                            "name": "list_downloads",
                            "description": "List downloaded files stored in the persistent workspace.",
                            "inputSchema": {"type": "object", "properties": {}},
                        },
                    ]
                },
            }
        )
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "list_downloads":
            names = sorted(p.name for p in DOWNLOADS_DIR.iterdir() if p.is_file())
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(names, ensure_ascii=False)}]}})
        if name == "run_browser_task":
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "prompt is required"}})
            rec = TaskRecord(id=uuid.uuid4().hex[:12], prompt=prompt)
            TASKS[rec.id] = rec
            max_steps = args.get("max_steps")
            await execute_agent_task(rec, int(max_steps) if isinstance(max_steps, int) else None)
            text = rec.result if rec.status == "completed" else f"ERROR ({rec.status}): {rec.error}"
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"isError": rec.status != "completed", "content": [{"type": "text", "text": text or ""}]},
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}})
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
