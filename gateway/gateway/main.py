"""Gateway: einziger Weg ins Internet.

Aufgaben:
  - Weiterleitung von Anfragen an das Frontier-Modell (Anthropic)
  - Websuche (DuckDuckGo) und Abruf der Ergebnisseiten
  - Schutz vor Datenabfluss (DLP: Sperrliste + Fingerabdrücke aus dem lokalen Archiv)
  - Vollständiges Protokoll jedes ausgehenden Versuchs (JSONL)
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
# Abo-Zugang über Claude Code (nur für persönliche Demo-Nutzung, nicht für den Bürobetrieb)
CLAUDE_CODE_OAUTH_TOKEN = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
# Auswählbare Modelle (erstes = Standard); gilt für beide Zugangswege
FRONTIER_MODELS = [m.strip() for m in os.environ.get(
    "FRONTIER_MODELS", "claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5,claude-fable-5-2").split(",") if m.strip()]
FRONTIER_MODEL = os.environ.get("FRONTIER_MODEL", "").strip() or FRONTIER_MODELS[0]
if FRONTIER_MODEL not in FRONTIER_MODELS:
    FRONTIER_MODELS.insert(0, FRONTIER_MODEL)
# Zugangsweg: "api" (API-Schlüssel) oder "abo" (Claude-Abo über Claude Code); API hat Vorrang
FRONTIER_BACKEND = "api" if ANTHROPIC_API_KEY else ("abo" if CLAUDE_CODE_OAUTH_TOKEN else "")
# Gemeinsames Geheimnis mit der App für /policy und /audit
GATEWAY_TOKEN = os.environ.get("GATEWAY_TOKEN", "").strip()
MAX_REDIRECTS = 5
CLAUDE_TIMEOUT = float(os.environ.get("CLAUDE_TIMEOUT", "300"))
LOG_DIR = Path(os.environ.get("LOG_DIR", "/logs"))
AUDIT_FILE = LOG_DIR / "audit.jsonl"
POLICY_FILE = LOG_DIR / "policy.json"

SYSTEM_PROMPT = (
    "Du bist ein hilfreicher Assistent für ein Architekturbüro. "
    "Antworte auf Deutsch, sofern nicht anders gewünscht."
)
USER_AGENT = "Mozilla/5.0 (compatible; ArchiAI-Demo/0.1)"
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_PAGE_CHARS = 4000
FINGERPRINT_LABEL = "Textabschnitt aus lokalem Archiv"
MAX_MATCHES = 10

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("gateway")

# ---------------------------------------------------------------------------
# Fingerabdrücke (muss exakt der Funktion in der App entsprechen)
# ---------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")  # unsichtbare Zeichen
    return re.sub(r"[\s_\-]+", " ", text.casefold()).strip()


def normalize_tokens(text: str) -> list[str]:
    return re.sub(r"[^\w]+", " ", normalize_text(text)).split()


def shingles(text: str, n: int = 8) -> set[str]:
    t = normalize_tokens(text)
    return {" ".join(t[i:i + n]) for i in range(len(t) - n + 1)}


def fingerprint(shingle: str) -> str:
    return hashlib.sha256(shingle.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Richtlinie (Sperrliste + Fingerabdrücke)
# ---------------------------------------------------------------------------


class Policy:
    """Hält die aktuelle DLP-Richtlinie im Speicher (thread-sicher austauschbar)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.blocklist: list[str] = []
        self.fingerprints: set[str] = set()
        self.pattern: re.Pattern[str] | None = None
        self.loaded = False
        self.complete = False

    def replace(self, blocklist: list[str], fingerprints: list[str], complete: bool = True) -> None:
        terms = sorted({normalize_text(t) for t in blocklist if len(normalize_text(t)) >= 3},
                       key=len, reverse=True)
        pattern = None
        if terms:
            alternatives = "|".join(re.escape(t) for t in terms)
            # Wortgrenzen auch für Begriffe mit Sonderzeichen am Rand
            pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE)
        with self.lock:
            self.blocklist = terms
            self.fingerprints = {f.strip().lower() for f in fingerprints if f.strip()}
            self.pattern = pattern
            self.loaded = True
            self.complete = complete

    def check(self, text: str) -> tuple[bool, str | None, list[str]]:
        """Prüft einen Text. Rückgabe: (blockiert, Begründung, Treffer)."""
        with self.lock:
            pattern, fps = self.pattern, self.fingerprints
            ready = self.loaded and self.complete
        if not ready:  # im Zweifel sperren
            return True, "Keine vollständige DLP-Richtlinie geladen.", []
        matches: list[str] = []
        if pattern is not None:
            seen: set[str] = set()
            for m in pattern.finditer(normalize_text(text)):
                key = m.group(0).lower()
                if key not in seen:
                    seen.add(key)
                    matches.append(m.group(0))
        term_hit = bool(matches)
        fp_hit = bool(fps) and any(fingerprint(s) in fps for s in shingles(text))
        if fp_hit:
            matches.append(FINGERPRINT_LABEL)
        if not matches:
            return False, None, []
        if term_hit and fp_hit:
            reason = "Gesperrte Begriffe und Textabschnitte aus dem lokalen Archiv erkannt."
        elif term_hit:
            reason = "Gesperrte Begriffe erkannt (z. B. Projekt- oder Kundennamen)."
        else:
            reason = "Wörtlicher Textabschnitt aus dem lokalen Archiv erkannt."
        return True, reason, matches[:MAX_MATCHES]


policy = Policy()


def load_policy() -> None:
    if not POLICY_FILE.exists():
        log.info("Keine gespeicherte Richtlinie gefunden – starte mit leerer Richtlinie.")
        return
    try:
        data = json.loads(POLICY_FILE.read_text(encoding="utf-8"))
        policy.replace(data.get("blocklist", []), data.get("fingerprints", []), data.get("complete", False))
        log.info("Richtlinie geladen: %d Begriffe, %d Fingerabdrücke.",
                 len(policy.blocklist), len(policy.fingerprints))
    except Exception as exc:  # noqa: BLE001
        log.error("Richtlinie konnte nicht geladen werden: %s", exc)


def save_policy(blocklist: list[str], fingerprints: list[str], complete: bool) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = POLICY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"blocklist": blocklist, "fingerprints": fingerprints, "complete": complete},
                              ensure_ascii=False), encoding="utf-8")
    tmp.replace(POLICY_FILE)


# ---------------------------------------------------------------------------
# Protokoll
# ---------------------------------------------------------------------------

audit_lock = threading.Lock()


def audit(kind: str, decision: str, payload, reason: str | None = None,
          matches: list[str] | None = None, user: str | None = None) -> None:
    """Schreibt einen Eintrag in das Protokoll (eine JSON-Zeile)."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "decision": decision,
        "reason": reason,
        "payload": payload,
        "matches": matches or [],
        "user": user,
    }
    line = json.dumps(entry, ensure_ascii=False)
    with audit_lock:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with AUDIT_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# ---------------------------------------------------------------------------
# API-Modelle
# ---------------------------------------------------------------------------


class PolicyIn(BaseModel):
    blocklist: list[str] = Field(default_factory=list)
    fingerprints: list[str] = Field(default_factory=list)
    complete: bool = True


class ChatMessage(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str


class ChatIn(BaseModel):
    messages: list[ChatMessage]
    user: str | None = None
    model: str | None = None


class SearchIn(BaseModel):
    queries: list[str]
    max_results: int = Field(default=5, ge=1, le=20)
    fetch_pages: int = Field(default=3, ge=0, le=10)


app = FastAPI(title="Archi-AI Gateway")


@app.on_event("startup")
def on_startup() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    load_policy()
    log.info("Gateway gestartet. Frontier-Modell: %s, Zugang: %s.", FRONTIER_MODEL,
             {"api": "API-Schlüssel", "abo": "Claude-Abo (Claude Code)"}.get(FRONTIER_BACKEND, "nicht konfiguriert"))


# ---------------------------------------------------------------------------
# Endpunkte
# ---------------------------------------------------------------------------


@app.get("/health")
def health() -> dict:
    return {
        "ok": True,
        "frontier_configured": bool(FRONTIER_BACKEND),
        "frontier_backend": FRONTIER_BACKEND or None,
        "frontier_models": FRONTIER_MODELS,
        "frontier_default_model": FRONTIER_MODEL,
        "blocklist_size": len(policy.blocklist),
        "fingerprint_count": len(policy.fingerprints),
    }


def require_token(x_gateway_token: str = Header(default="")) -> None:
    if not GATEWAY_TOKEN or not hmac.compare_digest(x_gateway_token.encode(), GATEWAY_TOKEN.encode()):
        raise HTTPException(401, "Gateway-Token fehlt oder ist falsch")


@app.post("/policy", dependencies=[Depends(require_token)])
def update_policy(body: PolicyIn) -> dict:
    policy.replace(body.blocklist, body.fingerprints, body.complete)
    save_policy(body.blocklist, body.fingerprints, body.complete)
    counts = {"blocklist_size": len(policy.blocklist), "fingerprint_count": len(policy.fingerprints)}
    # Nur Anzahl protokollieren, nicht die Inhalte der Richtlinie
    audit("policy", "erlaubt", counts, reason="Richtlinie aktualisiert")
    log.info("Richtlinie aktualisiert: %d Begriffe, %d Fingerabdrücke.",
             counts["blocklist_size"], counts["fingerprint_count"])
    return {"ok": True, **counts}


@app.post("/frontier/chat")
def frontier_chat(body: ChatIn) -> dict:
    messages = [m.model_dump() for m in body.messages]
    full_text = "\n\n".join(m["content"] for m in messages)

    blocked, reason, matches = policy.check(full_text)
    if blocked:
        audit("frontier", "blockiert", messages, reason, matches, body.user)
        raise HTTPException(403, detail={"blocked": True, "reason": reason, "matches": matches})

    model = body.model or FRONTIER_MODEL
    if model not in FRONTIER_MODELS:
        raise HTTPException(400, detail=f"Modell nicht freigegeben: {model}")

    if not FRONTIER_BACKEND:
        audit("frontier", "fehler", messages, "Kein Frontier-Zugang konfiguriert", [], body.user)
        raise HTTPException(503, detail="Kein Frontier-Zugang konfiguriert (ANTHROPIC_API_KEY oder CLAUDE_CODE_OAUTH_TOKEN).")

    if FRONTIER_BACKEND == "abo":
        return frontier_via_claude_code(messages, model, body.user)

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        resp = client.messages.create(
            model=model,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            messages=messages,
        )
    except anthropic.APIStatusError as exc:
        msg = f"Anthropic-API meldet Fehler {exc.status_code}: {exc.message}"
        audit("frontier", "fehler", messages, msg, [], body.user)
        raise HTTPException(502, detail=msg) from exc
    except anthropic.APIConnectionError as exc:
        msg = "Anthropic-API nicht erreichbar (Verbindungsfehler oder Zeitüberschreitung)."
        audit("frontier", "fehler", messages, msg, [], body.user)
        raise HTTPException(502, detail=msg) from exc
    except anthropic.AnthropicError as exc:
        msg = f"Fehler bei der Anfrage an das Frontier-Modell: {exc}"
        audit("frontier", "fehler", messages, msg, [], body.user)
        raise HTTPException(502, detail=msg) from exc

    answer = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    audit("frontier", "erlaubt", messages, f"API · {model}", [], body.user)
    return {
        "answer": answer,
        "model": model,
        "usage": {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens},
    }


def cli_safe(text: str) -> str:
    return "Nachricht:\n" + text.replace("@", "\uff20")


def frontier_via_claude_code(messages: list[dict], model: str, user: str | None) -> dict:
    """Frontier-Anfrage über die Claude-Code-CLI mit Abo-Token (claude setup-token).

    Ohne Werkzeuge, ohne MCP, ohne Sitzungsspeicher, in einem leeren Arbeitsordner:
    Claude Code sieht nur den übergebenen Gesprächstext.
    """
    import subprocess
    import tempfile

    *history, last = messages
    parts = []
    if history:
        parts.append("Bisheriger Gesprächsverlauf:")
        for m in history:
            parts.append(("Nutzer: " if m["role"] == "user" else "Assistent: ") + m["content"])
        parts.append("\nAktuelle Nachricht des Nutzers:")
    parts.append(last["content"])
    # Die CLI wertet "@pfad" als Dateiverweis und "/…" am Anfang als Befehl aus.
    prompt = cli_safe("\n\n".join(parts))

    with tempfile.TemporaryDirectory() as workdir:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": workdir,
               "CLAUDE_CODE_OAUTH_TOKEN": CLAUDE_CODE_OAUTH_TOKEN}
        cmd = ["claude", "-p", "--output-format", "json", "--model", model,
               "--system-prompt", SYSTEM_PROMPT, "--tools", "", "--strict-mcp-config",
               "--no-session-persistence"]
        try:
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                                  cwd=workdir, env=env, timeout=CLAUDE_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            msg = "Claude Code: Zeitüberschreitung."
            audit("frontier", "fehler", messages, msg, [], user)
            raise HTTPException(502, detail=msg) from exc
        except FileNotFoundError as exc:
            msg = "Claude Code ist im Gateway nicht installiert."
            audit("frontier", "fehler", messages, msg, [], user)
            raise HTTPException(502, detail=msg) from exc

    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out = {"is_error": True, "result": (proc.stderr or proc.stdout or "").strip()[:500]}
    if proc.returncode != 0 or out.get("is_error"):
        msg = f"Claude Code meldet Fehler: {str(out.get('result') or proc.stderr)[:500]}"
        audit("frontier", "fehler", messages, msg, [], user)
        raise HTTPException(502, detail=msg)

    usage = out.get("usage") or {}
    audit("frontier", "erlaubt", messages, f"Claude-Abo · {model}", [], user)
    return {
        "answer": out.get("result", ""),
        "model": model,
        "usage": {"input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens")},
    }


def public_ip(host: str, port: int) -> str:
    """Löst den Namen auf; nur öffentliche Adressen sind erlaubt (Schutz vor SSRF)."""
    ips = [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    for ip in ips:
        addr = ipaddress.ip_address(ip.split("%")[0])
        if not addr.is_global or addr.is_multicast:
            raise ValueError("Adresse im internen Netz ist nicht erlaubt")
    if not ips:
        raise ValueError("Name nicht auflösbar")
    return ips[0]


def fetch_page_text(url: str) -> str:
    """Lädt eine Seite (max. 2 MB) und liefert den lesbaren Text (gekürzt).

    Jede Weiterleitung wird neu geprüft; verbunden wird mit genau der geprüften Adresse.
    """
    target = httpx.URL(url)
    for _ in range(MAX_REDIRECTS + 1):
        if target.scheme not in ("http", "https") or target.port not in (None, 80, 443):
            raise ValueError("Nur http und https auf den Standardports sind erlaubt")
        ip = public_ip(target.host, target.port or (443 if target.scheme == "https" else 80))
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            request = client.build_request(
                "GET", target.copy_with(host=ip),
                headers={"User-Agent": USER_AGENT, "Host": target.netloc.decode("ascii")},
                extensions={"sni_hostname": target.host})
            resp = client.send(request, stream=True)
            try:
                if resp.is_redirect:
                    target = target.join(resp.headers["location"])
                    continue
                resp.raise_for_status()
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= MAX_PAGE_BYTES:
                        break
                encoding = resp.encoding or "utf-8"
            finally:
                resp.close()
        break
    else:
        raise ValueError("Zu viele Weiterleitungen")
    html = b"".join(chunks)[:MAX_PAGE_BYTES].decode(encoding, errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()
    return text[:MAX_PAGE_CHARS]


@app.post("/web/search")
def web_search(body: SearchIn) -> dict:
    results: list[dict] = []
    blocked_queries: list[dict] = []
    seen_urls: set[str] = set()

    for query in body.queries:
        blocked, reason, matches = policy.check(query)
        if blocked:
            audit("websearch", "blockiert", query, reason, matches)
            blocked_queries.append({"query": query, "reason": reason, "matches": matches})
            continue
        try:
            hits = DDGS().text(query, region="de-de", max_results=body.max_results) or []
            audit("websearch", "erlaubt", query)
        except Exception as exc:  # noqa: BLE001
            msg = f"Websuche fehlgeschlagen: {exc}"
            audit("websearch", "fehler", query, msg)
            results.append({"query": query, "title": "", "url": "", "snippet": "",
                            "content": None, "error": msg})
            continue
        for hit in hits:
            url = hit.get("href") or hit.get("url") or ""
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            results.append({"query": query, "title": hit.get("title", ""), "url": url,
                            "snippet": hit.get("body", ""), "content": None})

    # Die ersten N Ergebnisseiten insgesamt abrufen
    to_fetch = [r for r in results if r["url"] and "error" not in r][: body.fetch_pages]
    for r in to_fetch:
        try:
            r["content"] = fetch_page_text(r["url"])
            audit("webfetch", "erlaubt", r["url"])
        except Exception as exc:  # noqa: BLE001
            msg = f"Seite konnte nicht geladen werden: {exc}"
            r["error"] = msg
            audit("webfetch", "fehler", r["url"], msg)

    return {"results": results, "blocked_queries": blocked_queries}


@app.get("/audit", dependencies=[Depends(require_token)])
def read_audit(limit: int = 100) -> dict:
    limit = max(1, min(limit, 5000))
    if not AUDIT_FILE.exists():
        return {"entries": []}
    with audit_lock:
        lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()
    entries = []
    for line in reversed(lines):
        if len(entries) >= limit:
            break
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"entries": entries}
