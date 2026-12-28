"""FastAPI-Einstiegspunkt der Archiv-App (Oberfläche, Chat, Archiv, Vorschau, Protokoll)."""

import io
import threading
import time
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import admin, chat, config, ingest, llm, store

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".tif", ".tiff", ".webp", ".bmp", ".gif"}

app = FastAPI(title="Archiv-Assistent")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_ingest_lock = threading.Lock()

# Je Benutzer die zuletzt für die Automatik freigegebene Frage (einmal verwendbar).
_auto_approved: dict[str, str] = {}

# Öffentliche Pfade ohne Anmeldung; alles andere unter /api verlangt eine gültige Sitzung.
PUBLIC_API = {"/api/login", "/api/logout", "/api/health"}


@app.middleware("http")
async def require_login(request: Request, call_next):
    # scope["path"] ist der Pfad, nach dem geroutet wird; request.url hängt auch vom Host-Header ab.
    path = request.scope["path"]
    if path.startswith("/api/") and path not in PUBLIC_API:
        user = admin.read_session(request.cookies.get(admin.SESSION_COOKIE))
        if not user:
            return JSONResponse({"detail": "Nicht angemeldet"}, status_code=401)
        request.state.user = user
    return await call_next(request)


def current_user(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(401, "Nicht angemeldet")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(403, "Nur für IT-Administratoren")
    return user


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def api_login(req: LoginRequest):
    user = admin.authenticate(req.username.strip(), req.password)
    if not user:
        raise HTTPException(401, "Benutzername oder Passwort falsch")
    resp = JSONResponse(user)
    resp.set_cookie(admin.SESSION_COOKIE, admin.make_session(user["username"]), httponly=True,
                    samesite="strict", max_age=admin.SESSION_HOURS * 3600)
    return resp


@app.post("/api/logout")
def api_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(admin.SESSION_COOKIE)
    return resp


@app.get("/api/me")
def api_me(user: dict = Depends(current_user)):
    return {**user, **admin.permissions(user)}


class ChatRequest(BaseModel):
    mode: str = "local"
    message: str
    history: list[dict] = []
    model: str | None = None  # nur im Frontier-Modus
    auto: bool = False        # True: automatisch weitergeleitet (Schalter „AI automatisch fragen“)


class WebRequest(BaseModel):
    question: str
    queries: list[str] = []
    history: list[dict] = []


def _push_policy_safe() -> None:
    """Überträgt die Sperrliste ans Gateway und wiederholt, bis es gelingt.

    Ohne gültige Richtlinie lehnt das Gateway alle Anfragen nach außen ab.
    """
    delay = 2
    while True:
        try:
            if ingest.push_policy():
                return
        except Exception:
            pass
        time.sleep(delay)
        delay = min(delay * 2, 60)


@app.on_event("startup")
def startup() -> None:
    store.init()
    threading.Thread(target=_push_policy_safe, daemon=True).start()


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


def _auto_check(user: dict, question: str, result: dict) -> dict:
    """Prüft die Automatik-Kriterien der IT für eine lokal verarbeitete Frage."""
    _auto_approved.pop(user["username"], None)
    if not admin.permissions(user)["auto_allowed"]:
        return {"auto_forward": False, "auto_unmet": []}
    try:
        terms = store.blocklist_terms()
    except Exception:
        return {"auto_forward": False, "auto_unmet": ["Sperrliste nicht verfügbar"]}
    score = max((s["score"] for s in result["sources"]), default=0.0)
    unmet = admin.auto_unmet(question, result["offer_web"], score, terms)
    if not unmet:
        _auto_approved[user["username"]] = question
    return {"auto_forward": not unmet, "auto_unmet": unmet}


@app.post("/api/chat")
async def api_chat(req: ChatRequest, user: dict = Depends(current_user)):
    if not req.message.strip():
        raise HTTPException(400, "Leere Nachricht")
    if req.mode == "frontier":
        # Serverseitige Prüfung der IT-Freigaben (die Oberfläche blendet nur aus)
        perm = admin.permissions(user)
        if not perm["frontier_allowed"]:
            raise HTTPException(403, "Claude ist für Ihr Team nicht freigegeben.")
        if req.auto and not perm["auto_allowed"]:
            raise HTTPException(403, "„AI automatisch fragen“ ist für Ihr Team nicht freigegeben.")
        # Automatisch nur die Frage, die eben alle Kriterien erfüllt hat
        if req.auto and _auto_approved.pop(user["username"], None) != req.message.strip():
            raise HTTPException(403, "Die Frage erfüllt die Kriterien für die automatische Weitergabe nicht.")
        model = req.model or perm["default_model"]
        if model not in perm["models"]:
            raise HTTPException(403, f"Modell nicht freigegeben: {model}")
        admin.log_usage(user, "frontier", model, req.auto)
        return await run_in_threadpool(chat.answer_frontier, req.message, req.history, model)
    if req.mode == "local":
        admin.log_usage(user, "local")
        result = await run_in_threadpool(chat.answer_local, req.message, req.history)
        return {**result, **await run_in_threadpool(_auto_check, user, req.message.strip(), result)}
    raise HTTPException(400, f"Unbekannter Modus: {req.mode}")


@app.post("/api/web")
async def api_web(req: WebRequest, user: dict = Depends(current_user)):
    if not req.queries:
        raise HTTPException(400, "Keine Suchanfragen freigegeben")
    admin.log_usage(user, "web")
    return await run_in_threadpool(chat.answer_with_web, req.question, req.queries, req.history)


def _run_ingest(force: bool) -> None:
    try:
        ingest.run_ingest(force=force)
    finally:
        _ingest_lock.release()


@app.post("/api/ingest")
def api_ingest(force: bool = False, _: dict = Depends(require_admin)):
    if not ingest.STATUS.get("running") and _ingest_lock.acquire(blocking=False):
        threading.Thread(target=_run_ingest, args=(force,), daemon=True).start()
    return ingest.STATUS


@app.get("/api/ingest/status")
def api_ingest_status(_: dict = Depends(require_admin)):
    return {**ingest.STATUS, "stats": store.stats()}


@app.get("/api/documents")
def api_documents(_: dict = Depends(require_admin)):
    return store.list_documents()


@app.get("/api/documents/{doc_id}")
def api_document(doc_id: int, _: dict = Depends(current_user)):
    doc = store.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "Dokument nicht gefunden")
    return {**doc, "entities": store.entities_for_document(doc_id),
            "related": store.related_documents(doc_id, limit=10)}


def _safe_path(doc_id: int) -> Path:
    """Liefert den Originalpfad – nur wenn er innerhalb von ARCHIVE_DIR liegt."""
    doc = store.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "Dokument nicht gefunden")
    root = config.ARCHIVE_DIR.resolve()
    path = (root / doc["rel_path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "Datei nicht verfügbar")
    return path


# Nur diese Typen darf der Browser anzeigen; alles andere (HTML, SVG, …) wird heruntergeladen.
INLINE_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
                ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}


def _file_response(path: Path) -> FileResponse:
    media = INLINE_TYPES.get(path.suffix.lower())
    headers = {"X-Content-Type-Options": "nosniff"}
    if media != "application/pdf":  # der PDF-Betrachter läuft nicht in einer Sandbox
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return FileResponse(path, filename=path.name, media_type=media or "application/octet-stream",
                        content_disposition_type="inline" if media else "attachment", headers=headers)


@app.get("/api/files/{doc_id}")
def api_file(doc_id: int, _: dict = Depends(current_user)):
    return _file_response(_safe_path(doc_id))


@app.get("/api/files/{doc_id}/page/{n}.png")
def api_file_page(doc_id: int, n: int, _: dict = Depends(current_user)):
    path = _safe_path(doc_id)
    ext = path.suffix.lower()
    if ext == ".pdf":
        import fitz  # PyMuPDF

        with fitz.open(path) as pdf:
            if n < 1 or n > pdf.page_count:
                raise HTTPException(404, "Seite nicht vorhanden")
            png = pdf[n - 1].get_pixmap(dpi=110).tobytes("png")
        return Response(png, media_type="image/png")
    if ext in IMAGE_EXT:
        from PIL import Image, ImageOps

        try:
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img).convert("RGB")
                img.thumbnail((1600, 1600))
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=85)
        except Exception:
            raise HTTPException(415, "Bildvorschau nicht möglich")
        return Response(buf.getvalue(), media_type="image/jpeg")
    raise HTTPException(415, "Keine Seitenvorschau für diesen Dateityp")


@app.get("/api/audit")
def api_audit(limit: int = 100, _: dict = Depends(require_admin)):
    try:
        r = httpx.get(f"{config.GATEWAY_URL}/audit", params={"limit": limit}, headers=config.gateway_headers(), timeout=15)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        return {"entries": [], "error": f"Gateway nicht erreichbar: {exc}"}


@app.get("/api/health")
def api_health():
    try:
        h = llm.health()
    except Exception as exc:
        h = {"llm": False, "embed": False, "detail": str(exc)}
    try:
        gateway = httpx.get(f"{config.GATEWAY_URL}/health", timeout=5).json()
    except Exception:
        gateway = {"ok": False}
    try:
        stats = store.stats()
    except Exception:
        stats = {}
    return {"llm": h.get("llm"), "embed": h.get("embed"), "detail": h.get("detail"),
            "gateway": gateway, "stats": stats}


# ---------------------------------------------------------------------------
# Administration (nur IT)
# ---------------------------------------------------------------------------

@app.get("/api/admin/settings")
def api_admin_settings(_: dict = Depends(require_admin)):
    return {"teams": admin.teams(), "all_models": admin.ALL_MODELS, "settings": admin.load_settings()}


@app.put("/api/admin/settings")
def api_admin_save(body: dict, _: dict = Depends(require_admin)):
    saved = admin.save_settings(body)
    # Zusätzliche Sperrbegriffe sofort ans Gateway übertragen
    threading.Thread(target=_push_policy_safe, daemon=True).start()
    return saved


@app.get("/api/admin/usage")
def api_admin_usage(_: dict = Depends(require_admin)):
    return admin.usage()
