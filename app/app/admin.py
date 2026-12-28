"""Anmeldung, Rollen, IT-Einstellungen und Nutzungsprotokoll (Demo).

In Produktion ersetzt Single Sign-on mit dem Büroverzeichnis (AD/Entra-Gruppen) die lokale Nutzerliste.
Hier: Nutzer aus Umgebungsvariablen (Test-Zugänge, siehe .env), Passwörter als scrypt-Hash,
Sitzungen als HMAC-signiertes Cookie. Alle Rechte werden serverseitig geprüft.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone

from app import config, store

SESSION_COOKIE = "archiv_session"
SESSION_HOURS = 12
_SECRET = (os.environ.get("SESSION_SECRET") or secrets.token_hex(32)).encode()

SETTINGS_FILE = config.DATA_DIR / "admin_settings.json"
USAGE_FILE = config.DATA_DIR / "usage.jsonl"
_lock = threading.Lock()

ALL_MODELS = [m.strip() for m in os.environ.get(
    "FRONTIER_MODELS", "claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5,claude-fable-5-2").split(",") if m.strip()]

DEFAULT_SETTINGS = {
    "frontier_teams": [],        # Teams, die Claude nutzen dürfen (Standard: keines)
    "auto_claude_teams": [],     # Teams, die „AI automatisch fragen“ einschalten dürfen
    "allowed_models": ALL_MODELS[:],
    "default_model": ALL_MODELS[0] if ALL_MODELS else None,
    "extra_blocklist": [],       # zusätzliche Sperrbegriffe für das Gateway
}

# Kriterien für die automatische Weitergabe an Claude; alle aktiven müssen erfüllt sein.
# Das Kriterium „Team“ steht in auto_claude_teams.
DEFAULT_AUTO_CRITERIA = {
    "no_answer": True,           # nur, wenn das Archiv keine Antwort hat
    "keywords": [],              # Themen-Stichwörter; leer = nicht geprüft
    "min_score": 0.0,            # Mindestwert des besten Treffers (0–1); 0 = nicht geprüft
    "no_confidential": True,     # keine Sperrbegriffe in der Frage
}


# ---------------------------------------------------------------------------
# Nutzer (Demo): DEMO_USERS="benutzer:Name:team:rolle:passwort;…"
# ---------------------------------------------------------------------------

def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)


def _load_users() -> dict:
    users = {}
    for entry in os.environ.get("DEMO_USERS", "").split(";"):
        parts = entry.strip().split(":", 4)
        if len(parts) != 5:
            continue
        username, name, team, role, password = parts
        salt = os.urandom(16)
        users[username] = {"username": username, "name": name, "team": team,
                           "role": "admin" if role == "admin" else "user",
                           "salt": salt, "hash": _hash(password, salt)}
    return users


USERS = _load_users()


def teams() -> list[str]:
    return sorted({u["team"] for u in USERS.values()})


def authenticate(username: str, password: str) -> dict | None:
    u = USERS.get(username)
    if not u or not hmac.compare_digest(_hash(password, u["salt"]), u["hash"]):
        return None
    return public_user(u)


def public_user(u: dict) -> dict:
    return {"username": u["username"], "name": u["name"], "role": u["role"], "team": u["team"]}


# ---------------------------------------------------------------------------
# Sitzung (signiertes Cookie: benutzer|ablauf|signatur)
# ---------------------------------------------------------------------------

def make_session(username: str) -> str:
    expiry = str(int(time.time()) + SESSION_HOURS * 3600)
    payload = f"{username}|{expiry}"
    sig = hmac.new(_SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def read_session(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        username, expiry, sig = base64.urlsafe_b64decode(token.encode()).decode().split("|")
    except Exception:
        return None
    good = hmac.new(_SECRET, f"{username}|{expiry}".encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good) or int(expiry) < time.time():
        return None
    u = USERS.get(username)
    return public_user(u) if u else None


# ---------------------------------------------------------------------------
# IT-Einstellungen
# ---------------------------------------------------------------------------

def load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    criteria = {**DEFAULT_AUTO_CRITERIA, **data.get("auto_criteria", {})}
    return {**DEFAULT_SETTINGS, **data, "auto_criteria": criteria}


def save_settings(new: dict) -> dict:
    s = load_settings()
    known = set(teams())
    s["frontier_teams"] = sorted(set(new.get("frontier_teams", [])) & known)
    # Automatik nur für Teams, die Claude überhaupt nutzen dürfen
    s["auto_claude_teams"] = sorted(set(new.get("auto_claude_teams", [])) & set(s["frontier_teams"]))
    allowed = [m for m in new.get("allowed_models", []) if m in ALL_MODELS]
    s["allowed_models"] = allowed
    dm = new.get("default_model")
    s["default_model"] = dm if dm in allowed else (allowed[0] if allowed else None)
    s["extra_blocklist"] = sorted({t.strip() for t in new.get("extra_blocklist", []) if t and len(t.strip()) >= 3})
    c = {**s["auto_criteria"], **(new.get("auto_criteria") or {})}
    try:
        min_score = min(max(float(c["min_score"]), 0.0), 1.0)
    except (TypeError, ValueError):
        min_score = 0.0
    s["auto_criteria"] = {"no_answer": bool(c["no_answer"]),
                          "keywords": sorted({str(k).strip() for k in c["keywords"] if str(k).strip()}),
                          "min_score": min_score,
                          "no_confidential": bool(c["no_confidential"])}
    with _lock:
        SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    return s


def permissions(user: dict) -> dict:
    s = load_settings()
    frontier = user["team"] in s["frontier_teams"] and bool(s["allowed_models"])
    return {"frontier_allowed": frontier,
            "auto_allowed": frontier and user["team"] in s["auto_claude_teams"],
            "models": s["allowed_models"] if frontier else [],
            "default_model": s["default_model"] if frontier else None}


def auto_unmet(question: str, no_answer: bool, score: float, blocked_terms: list[str]) -> list[str]:
    """Nicht erfüllte Kriterien der Automatik (leere Liste = Frage darf automatisch an Claude).

    Das Team wird separat über permissions()["auto_allowed"] geprüft. Die Sperrbegriffe werden wie
    im Gateway als ganze Wörter verglichen; Stichwörter auch innerhalb zusammengesetzter Wörter.
    """
    c = load_settings()["auto_criteria"]
    text = question.lower()
    unmet = []
    if c["no_answer"] and not no_answer:
        unmet.append("das Archiv hat eine Antwort")
    if c["keywords"] and not any(k.lower() in text for k in c["keywords"]):
        unmet.append("kein Themen-Stichwort in der Frage")
    if score < c["min_score"]:
        unmet.append(f"Trefferwert {score:.2f} unter dem Mindestwert {c['min_score']:.2f}")
    if c["no_confidential"] and any(store.contains_term(question, t) for t in blocked_terms):
        unmet.append("vertraulicher Begriff in der Frage")
    return unmet


# ---------------------------------------------------------------------------
# Nutzungsprotokoll (nur Zähldaten, keine Fragetexte)
# ---------------------------------------------------------------------------

def log_usage(user: dict, mode: str, model: str | None = None, auto: bool = False) -> None:
    entry = {"timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "username": user["username"], "team": user["team"], "mode": mode, "model": model, "auto": auto}
    with _lock:
        with USAGE_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def usage(recent: int = 50) -> dict:
    try:
        rows = [json.loads(line) for line in USAGE_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    except FileNotFoundError:
        rows = []

    def tally(key: str) -> list[dict]:
        out: dict[str, dict] = {}
        for r in rows:
            k = r[key]
            d = out.setdefault(k, {key: k, **({"team": r["team"]} if key == "username" else {}),
                                   "local": 0, "frontier": 0, "frontier_auto": 0, "web": 0})
            if r["mode"] == "frontier":
                d["frontier_auto" if r.get("auto") else "frontier"] += 1
            elif r["mode"] in ("local", "web"):
                d[r["mode"]] += 1
        return sorted(out.values(), key=lambda d: d[key])

    return {"by_team": tally("team"), "by_user": tally("username"), "recent": rows[-recent:][::-1]}
