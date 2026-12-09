from __future__ import annotations
import os, secrets, shutil, sqlite3, subprocess, time, urllib.request
from pathlib import Path
from aiohttp import web
from dotenv import load_dotenv
ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", encoding="utf-8")
HOST = "127.0.0.1"
PORT = int(os.getenv("REMOTE_ADMIN_PORT", "8787"))
TOKEN = os.getenv("REMOTE_ADMIN_TOKEN", "").strip()
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

def authorized(handler):
    async def wrapped(request: web.Request):
        value = request.headers.get("Authorization", "")
        provided = value[7:].strip() if value.startswith("Bearer ") else ""
        if not TOKEN or not provided or not secrets.compare_digest(provided, TOKEN):
            return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)
    return wrapped

def hidden_startup():
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    return startup

def launch_script(name: str, *args: str) -> None:
    log = ROOT / "logs" / "remote-admin.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    stream = log.open("a", encoding="utf-8")
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
             "-File", str(ROOT / name), *args],
            cwd=ROOT, startupinfo=hidden_startup(),
            creationflags=CREATE_NO_WINDOW,
            stdout=stream, stderr=stream,
        )
    finally:
        stream.close()


def ollama_executable() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    candidates = []
    if local:
        candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(Path(program_files) / "Ollama" / "ollama.exe")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    found = shutil.which("ollama")
    return Path(found) if found else None

def process_exists(pattern: str) -> bool:
    query = "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*" + pattern + "*' } | Select-Object -First 1"
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", query],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW, timeout=10,
        )
        return bool(result.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False

def model_online() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/version", timeout=1) as response:
            return response.status == 200
    except Exception:
        return False

def db_metrics() -> dict[str, int]:
    db = ROOT / "data" / "bot.db"
    if not db.exists():
        return {"users": 0, "deleted24h": 0, "chats": 0}
    since = int(time.time()) - 86400
    try:
        with sqlite3.connect(db, timeout=5) as con:
            con.execute("PRAGMA query_only = ON")
            return {
                "users": int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0]),
                "deleted24h": int(con.execute("SELECT COUNT(*) FROM deletions WHERE deleted_at >= ?", (since,)).fetchone()[0]),
                "chats": int(con.execute("SELECT COUNT(*) FROM chats").fetchone()[0]),
            }
    except sqlite3.Error:
        return {"users": 0, "deleted24h": 0, "chats": 0}

@authorized
async def status(_request):
    return web.json_response({"ok": True, "bot": process_exists("app.main"), "model": model_online(), "metrics": db_metrics()})

@authorized
async def start_bot(_request):
    launch_script("start.ps1")
    return web.json_response({"ok": True, "message": "bot start requested"}, status=202)

@authorized
async def stop_bot(_request):
    launch_script("stop.ps1")
    return web.json_response({"ok": True, "message": "bot stop requested"}, status=202)

@authorized
async def start_model(_request):
    if model_online():
        return web.json_response({"ok": True, "message": "model already running"}, status=200)
    exe = ollama_executable()
    if not exe:
        return web.json_response({"error": "ollama executable not found"}, status=503)
    subprocess.Popen([str(exe), "serve"], cwd=ROOT, startupinfo=hidden_startup(), creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return web.json_response({"ok": True, "message": "model start requested"}, status=202)

@authorized
async def stop_model(_request):
    query = ("Get-CimInstance Win32_Process -Filter \"Name='ollama.exe'\" | "
             "Where-Object { $_.CommandLine -like '*serve*' } | "
             "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-Command", query],
            cwd=ROOT, startupinfo=hidden_startup(),
            creationflags=CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return web.json_response({"error": str(exc)}, status=500)
    return web.json_response({"ok": True, "message": "model stop requested"}, status=202)

async def health(_request):
    return web.json_response({"ok": True})

def build_app():
    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/api/v1/status", status)
    app.router.add_post("/api/v1/bot/start", start_bot)
    app.router.add_post("/api/v1/bot/stop", stop_bot)
    app.router.add_post("/api/v1/model/start", start_model)
    app.router.add_post("/api/v1/model/stop", stop_model)
    return app

if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("REMOTE_ADMIN_TOKEN is empty. Set it in .env before starting the remote API.")
    web.run_app(build_app(), host=HOST, port=PORT, print=None)
