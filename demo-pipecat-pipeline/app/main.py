import logging
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger as _loguru
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.middleware.cors import CORSMiddleware

from app.routers import agents, auth, browser, external_agent, inbound, livekit, outbound, reports, skills, telephony, whatsapp
from app.routers.external_agent import webhook_router as elevenlabs_webhook_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

# Pipecat uses loguru internally. Configure it to write to stderr in a
# consistent format so its pipeline errors/events appear in our log output.
_loguru.remove()
_loguru.add(
    sys.stderr,
    format="{time:YYYY-MM-DD HH:mm:ss.SSS} [{level}] {name}: {message}",
    level="DEBUG",
)

# ── IP Restriction ────────────────────────────────────────────────────────────
ALLOWED_IPS = {"45.64.194.62", "127.0.0.1", "106.221.195.244"}

# These paths are always public (Twilio, home, static, health)
_PUBLIC_EXACT    = {"/", "/check", "/check.html", "/health", "/favicon.ico", "/test", "/login"}
_PUBLIC_PREFIXES = ("/static/", "/calls/", "/check/probe/", "/ws/", "/api/auth/")

_BLOCKED_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Access Restricted — talkk.ai</title>
  <style>
    *,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
    body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
         background:#f0f5fb;min-height:100vh;display:flex;flex-direction:column;
         align-items:center;justify-content:center;padding:24px;color:#0d1a26}
    .card{background:#fff;border:1px solid #d1dde8;border-radius:16px;
          padding:48px 40px;max-width:440px;width:100%;text-align:center;
          box-shadow:0 4px 24px rgba(19,81,126,.08)}
    .lock{font-size:48px;margin-bottom:20px;line-height:1}
    h1{font-size:20px;font-weight:700;color:rgb(19,81,126);margin-bottom:10px}
    p{font-size:14px;color:#5a7a96;line-height:1.6}
    .ip{display:inline-block;margin-top:16px;padding:6px 14px;background:#f0f5fb;
        border:1px solid #d1dde8;border-radius:6px;font-size:12px;font-family:monospace;color:#5a7a96}
    a{display:inline-block;margin-top:28px;color:rgb(19,81,126);font-size:13px;
      font-weight:600;text-decoration:none}
    a:hover{text-decoration:underline}
  </style>
</head>
<body>
  <div class="card">
    <div class="lock">🔒</div>
    <h1>Access Restricted</h1>
    <p>This page is only available from authorised networks.
       Please connect from the allowed IP address to continue.</p>
    <div class="ip">Your IP is not authorised</div>
    <a href="/">&#8592; Back to Home</a>
  </div>
</body>
</html>"""


class IPRestrictionMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if os.getenv("DISABLE_IP_RESTRICTION", "").lower() in ("1", "true", "yes"):
            return await call_next(request)
        path = request.url.path
        if path in _PUBLIC_EXACT or any(path.startswith(p) for p in _PUBLIC_PREFIXES):
            return await call_next(request)
        # Respect X-Forwarded-For set by ngrok / reverse proxy
        forwarded = request.headers.get("X-Forwarded-For", "")
        client_ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "")
        if client_ip in ALLOWED_IPS:
            return await call_next(request)
        logging.getLogger(__name__).warning("Blocked request from %s → %s", client_ip, path)
        return HTMLResponse(
            content=_BLOCKED_HTML.replace("Your IP is not authorised", f"Your IP: {client_ip}"),
            status_code=403,
        )


# ── Lifespan (startup + shutdown) ─────────────────────────────────────────────

_livekit_process: subprocess.Popen | None = None
_log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _livekit_process

    # ── Startup ───────────────────────────────────────────────────────────────

    # Pre-load the Silero VAD ONNX model so the first call doesn't pay
    # the 2-3 second model-load cost.
    try:
        from pipecat.audio.vad.silero import SileroVADAnalyzer
        SileroVADAnalyzer()
        _log.info("Silero VAD model pre-loaded")
    except Exception as exc:
        _log.warning("Silero VAD pre-load failed: %s", exc)

    # Pre-warm OpenAI Realtime connection.
    try:
        from app.core.realtime_prewarm import start_warmup
        from app.config import settings as _s
        start_warmup("gpt-realtime-2", _s.OPENAI_API_KEY)
        _log.info("OpenAI Realtime pre-warm started")
    except Exception as exc:
        _log.warning("OpenAI Realtime pre-warm failed to start: %s", exc)

    # Ensure DB indexes.
    try:
        from app.services.auth import ensure_indexes
        await ensure_indexes()
        _log.info("Auth: users.email unique index ensured")
    except Exception as exc:
        _log.warning("Auth: failed to ensure users index: %s", exc)

    # Start LiveKit worker as a child process so its logs flow into the
    # same CloudWatch stream and it is cleaned up on container shutdown.
    try:
        _livekit_process = subprocess.Popen(
            [sys.executable, "livekit_worker.py", "start"],
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
        _log.info("LiveKit worker started (pid=%d)", _livekit_process.pid)
    except Exception as exc:
        _log.error("Failed to start LiveKit worker: %s", exc)

    yield  # ── App is running ─────────────────────────────────────────────────

    # ── Shutdown ──────────────────────────────────────────────────────────────

    if _livekit_process and _livekit_process.poll() is None:
        _log.info("Stopping LiveKit worker (pid=%d) …", _livekit_process.pid)
        _livekit_process.terminate()
        try:
            _livekit_process.wait(timeout=10)
            _log.info("LiveKit worker stopped cleanly")
        except subprocess.TimeoutExpired:
            _log.warning("LiveKit worker did not stop in time — killing")
            _livekit_process.kill()


# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(title="talkk.ai", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(IPRestrictionMiddleware)

# ── Routers ───────────────────────────────────────────────────────────────────

app.include_router(auth.router)
app.include_router(inbound.router)
app.include_router(outbound.router)
app.include_router(reports.router)
app.include_router(agents.router)
app.include_router(skills.router)
app.include_router(browser.router)
app.include_router(telephony.router)
app.include_router(whatsapp.router)
app.include_router(livekit.router)
app.include_router(external_agent.router)
app.include_router(elevenlabs_webhook_router)

# Alias so the Lambda's hardcoded /api/v1/call/records/elevenlabs/update also resolves.
from app.routers.external_agent import update_elevenlabs_record, ElevenLabsUpdateBody

@app.put("/api/v1/call/records/elevenlabs/update")
async def _el_update_alias(body: ElevenLabsUpdateBody) -> dict:
    return await update_elevenlabs_record(body)

# ── Static files & HTML pages ─────────────────────────────────────────────────

STATIC_DIR = Path(__file__).parent.parent / "static"
HTML_DIR   = STATIC_DIR / "html"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def welcome() -> FileResponse:
    return FileResponse(HTML_DIR / "index.html")


@app.get("/dial")
async def dial_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "dial.html")


@app.get("/check.html")
async def check_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "check.html")


@app.get("/reports")
async def reports_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "reports.html")


@app.get("/agents")
async def agents_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "agents.html")


@app.get("/agents/new")
async def agents_new_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "agents-edit.html")


@app.get("/agents/{agent_id}/edit")
async def agents_edit_ui(agent_id: str) -> FileResponse:
    return FileResponse(HTML_DIR / "agents-edit.html")


@app.get("/skills")
async def skills_list_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "skills-list.html")


@app.get("/skills/builder")
async def skills_builder_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "skills.html")


@app.get("/guide")
async def guide_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "impl-guide.html")


@app.get("/test")
async def test_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "test.html")


@app.get("/login")
async def login_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "login.html")


@app.get("/users")
async def users_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "users.html")


@app.get("/traces")
async def traces_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "traces.html")


@app.get("/governance")
async def governance_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "governance.html")


@app.get("/telephony")
async def telephony_ui() -> FileResponse:
    return FileResponse(HTML_DIR / "telephony.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")


# ── Health & probes ───────────────────────────────────────────────────────────

@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/check/probe/sarvam-stt")
async def probe_sarvam_stt() -> JSONResponse:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.get("https://api.sarvam.ai")
        return JSONResponse({"reachable": True}, status_code=200)
    except Exception:
        return JSONResponse({"reachable": False}, status_code=503)


@app.get("/check/probe/sarvam-tts")
async def probe_sarvam_tts() -> JSONResponse:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.get("https://api.sarvam.ai")
        return JSONResponse({"reachable": True}, status_code=200)
    except Exception:
        return JSONResponse({"reachable": False}, status_code=503)


@app.get("/check/probe/twilio")
async def probe_twilio() -> JSONResponse:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.get("https://api.twilio.com")
        return JSONResponse({"reachable": True}, status_code=200)
    except Exception:
        return JSONResponse({"reachable": False}, status_code=503)