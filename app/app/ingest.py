"""Einlesen des Archivs: Extraktion, Bildbeschreibung, Chunking, Embeddings, Entitäten, DLP-Richtlinie."""

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime
from pathlib import Path

import httpx

from . import config, extractors, llm, store

log = logging.getLogger(__name__)

VISION_PROMPT = ("Beschreibe dieses Bild für die Suche in einem Architekturarchiv: Was ist zu sehen "
                 "(Bauteil, Raum, Material, Zustand, Mängel, Planinhalt)? Gib allen lesbaren Text wörtlich wieder. "
                 "Antworte auf Deutsch, sachlich, ohne Einleitung.")

ENTITY_PROMPT = ("Extrahiere aus dem folgenden Text eines Architekturbüros die wichtigsten Entitäten. "
                 "Erlaubte Typen: projekt, person, firma, adresse, bauherr, bauteil, material, norm. "
                 "Antworte ausschließlich mit einer JSON-Liste von Objekten der Form "
                 '{"type": "...", "name": "..."} ohne weiteren Text. Keine erfundenen Angaben.\n\nText:\n')
LLM_ENTITY_TYPES = {"projekt", "person", "firma", "adresse", "bauherr", "bauteil", "material", "norm"}

STATUS: dict = {"running": False, "total": 0, "done": 0, "current": "", "errors": [],
                "started_on": None, "finished_on": None, "summary": {}}
_run_lock = threading.Lock()
_last_policy_error = ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# --- Dateien ------------------------------------------------------------------------------

def _walk(root: Path) -> list[Path]:
    """Alle sichtbaren Dateien unterhalb von root, neueste zuerst."""
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            if f.startswith((".", "~$")):
                continue
            path = Path(dirpath) / f
            # Verknüpfungen könnten aus dem Archiv hinausführen (z. B. auf .env)
            if path.is_symlink() or not path.is_file():
                continue
            files.append(path)
    def mtime(p):
        try:
            return p.stat().st_mtime
        except OSError:
            return 0
    return sorted(files, key=mtime, reverse=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _project(rel_path: str) -> str:
    parts = Path(rel_path).parts
    return parts[0] if len(parts) > 1 else ""


# --- Chunking -----------------------------------------------------------------------------

_SENT_RE = re.compile(r"(?<=[.!?;:])\s+|\n")


def _pieces(text: str, size: int) -> list[str]:
    """Zerlegt Text in Absätze bzw. Sätze, die jeweils höchstens size Zeichen lang sind."""
    out = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= size:
            out.append(para)
            continue
        for sent in _SENT_RE.split(para):
            sent = sent.strip()
            while len(sent) > size:  # überlange Sätze an Wortgrenzen hart teilen
                cut = sent.rfind(" ", 0, size)
                cut = cut if cut > size // 2 else size
                out.append(sent[:cut])
                sent = sent[cut:].strip()
            if sent:
                out.append(sent)
    return out


def _overlap_tail(text: str, overlap: int) -> str:
    if overlap <= 0 or len(text) <= overlap:
        return text if overlap > 0 else ""
    tail = text[-overlap:]
    m = re.search(r"(?<=[.!?])\s+|\n", tail)
    if m and m.end() < len(tail) - 20:
        return tail[m.end():]
    sp = tail.find(" ")
    return tail[sp + 1:] if 0 <= sp < len(tail) - 1 else tail


def chunk_text(text: str, size: int | None = None, overlap: int | None = None) -> list[str]:
    """Teilt Text in Abschnitte von etwa size Zeichen mit Überlappung an Absatz-/Satzgrenzen."""
    size = size or config.CHUNK_SIZE
    overlap = config.CHUNK_OVERLAP if overlap is None else overlap
    chunks, cur = [], ""
    for piece in _pieces(text, size):
        if cur and len(cur) + len(piece) + 1 > size:
            chunks.append(cur)
            tail = _overlap_tail(cur, overlap)
            cur = (tail + "\n" + piece) if tail and len(tail) + len(piece) + 1 <= size * 1.3 else piece
        else:
            cur = f"{cur}\n{piece}" if cur else piece
    if cur.strip():
        chunks.append(cur)
    return chunks


def _make_chunks(units: list[dict], project: str, rel_path: str) -> list[dict]:
    out = []
    for u in units:
        page = u.get("page")
        header = f"[{project or '–'} | {rel_path}" + (f" | Seite {page}]" if page else "]")
        for c in chunk_text(u.get("text") or ""):
            out.append({"text": f"{header}\n{c}", "page": page})
    return out


# --- Entitäten ----------------------------------------------------------------------------

_RE_ZEICHNUNG = re.compile(r"\b(?:\d{3,5}-)?[A-Z]{1,3}-\d{2,4}(?:-[A-Z0-9]{1,4})?\b")
_RE_RAUM = re.compile(r"\b(?:Raum|R)\s?(\d{1,2}\.\d{2,3})\b")
_RE_DATUM = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_RE_DIN = re.compile(r"\bDIN(?:\s+(?:EN|ISO|IEC|VDE))*\s+\d{2,5}(?:-\d+)*\b")
_RE_REGEL = re.compile(r"\b(EnEV|GEG|VOB(?:/[ABC])?|HOAI|BayBO|MBO|ArbStättV|ASR\s+A\d(?:\.\d)?)\b")
# Wörter müssen durch Leerraum getrennt sein, sonst wächst die Laufzeit exponentiell (ReDoS).
_RE_FIRMA = re.compile(
    r"(?<![\w.\-])"
    r"([A-ZÄÖÜ][\w.\-]{0,40}(?:[ \t]+(?:&[ \t]*)?[A-ZÄÖÜ][\w.\-]{0,40}){0,3}[ \t]+"
    r"(?:GmbH(?:[ \t]*&[ \t]*Co\.[ \t]*KG)?|PartG[ \t]+mbB|mbB|AG|KG|GbR|&[ \t]*Co\.(?:[ \t]*KG)?))(?![\w])")


def regex_entities(text: str, project: str = "") -> list[dict]:
    """Regelbasierte Entitäten: Zeichnungsnummern, Räume, Daten, Normen, Firmen, Projekt."""
    ents = []
    add = lambda t, n: ents.append({"type": t, "name": n.strip()})
    for m in _RE_ZEICHNUNG.finditer(text):
        if not m.group(0).startswith(("DIN-", "EN-", "ISO-")):
            add("zeichnung", m.group(0))
    for m in _RE_RAUM.finditer(text):
        add("raum", f"Raum {m.group(1)}")
    for m in _RE_DATUM.finditer(text):
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if 1 <= d <= 31 and 1 <= mo <= 12:
            add("datum", f"{d:02d}.{mo:02d}.{y}")
    for m in _RE_DIN.finditer(text):
        add("norm", re.sub(r"\s+", " ", m.group(0)))
    for m in _RE_REGEL.finditer(text):
        add("norm", re.sub(r"\s+", " ", m.group(1)))
    for m in _RE_FIRMA.finditer(text):
        name = re.sub(r"\s+", " ", m.group(1)).strip()
        if len(name) >= 5:
            add("firma", name)
    if project:
        add("projekt", project)
    return ents


def llm_entities(text: str) -> list[dict]:
    """Entitäten per Sprachmodell (robust gegen fehlerhaftes JSON)."""
    answer = llm.chat([{"role": "user", "content": ENTITY_PROMPT + text[:4000]}], temperature=0.0, max_tokens=1200)
    answer = re.sub(r"```(?:json)?", "", answer)
    start, end = answer.find("["), answer.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(answer[start:end + 1])
    except json.JSONDecodeError:
        data = [json.loads(m) for m in re.findall(r"\{[^{}]*\}", answer[start:end + 1]) if _is_json(m)]
    out = []
    for e in data if isinstance(data, list) else []:
        if isinstance(e, dict):
            t, n = str(e.get("type", "")).strip().lower(), str(e.get("name", "")).strip()
            if t in LLM_ENTITY_TYPES and 2 <= len(n) <= 200:
                out.append({"type": t, "name": n})
    return out


def _is_json(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except json.JSONDecodeError:
        return False


# --- Einzeldatei --------------------------------------------------------------------------

def _process(path: Path, rel_path: str, meta: dict) -> None:
    res = extractors.extract(path)
    project = meta["project"]
    units = list(res["chunks"])
    note = res["note"]
    if config.VISION_ENABLED:
        for img in res["images"]:
            try:
                desc = llm.describe_image(img["bytes"], VISION_PROMPT, img.get("mime", "image/png"))
                if desc:
                    units.append({"text": "Bildbeschreibung: " + desc, "page": img.get("page")})
            except Exception as exc:
                STATUS["errors"].append(f"{rel_path}: Bildbeschreibung fehlgeschlagen ({exc})")
    elif res["images"]:
        note = (note + "; " if note else "") + f"{len(res['images'])} Bild(er) nicht beschrieben (Vision aus)"
    if not any((u.get("text") or "").strip() for u in units):  # wenigstens Dateiname/Pfad auffindbar machen
        units = [{"text": f"Datei {rel_path} ({res['kind']}). {note}".strip(), "page": None}]
    doc_id = store.upsert_document(meta | {"kind": res["kind"], "title": res["title"],
                                           "status": res["status"], "note": note})
    store.replace_chunks(doc_id, _make_chunks(units, project, rel_path))
    full = Path(rel_path).name + "\n" + "\n\n".join(u["text"] for u in units if u.get("text"))
    ents = regex_entities(full, project)
    if config.ENTITY_LLM:
        try:
            ents += llm_entities(full)
        except Exception as exc:
            STATUS["errors"].append(f"{rel_path}: LLM-Entitäten fehlgeschlagen ({exc})")
    store.replace_entities(doc_id, ents)


# --- DLP-Richtlinie -----------------------------------------------------------------------

def push_policy() -> bool:
    """Überträgt Sperrbegriffe und Fingerabdrücke an das Gateway."""
    global _last_policy_error
    try:
        prints, complete = store.fingerprints()
        payload = {"blocklist": store.blocklist_terms(), "fingerprints": prints, "complete": complete}
        r = httpx.post(f"{config.GATEWAY_URL}/policy", json=payload, headers=config.gateway_headers(),
                       timeout=300)
        r.raise_for_status()
        if not complete:
            _last_policy_error = "Fingerabdrücke unvollständig (MAX_FINGERPRINTS), Anfragen nach außen gesperrt"
            log.warning(_last_policy_error)
            STATUS["errors"].append(_last_policy_error)
            return True
        _last_policy_error = ""
        log.info("DLP-Richtlinie übertragen: %d Begriffe, %d Fingerabdrücke",
                 len(payload["blocklist"]), len(payload["fingerprints"]))
        return True
    except Exception as exc:
        _last_policy_error = f"{type(exc).__name__}: {exc}"
        log.warning("DLP-Richtlinie konnte nicht übertragen werden: %s", _last_policy_error)
        return False


# --- Gesamtlauf ---------------------------------------------------------------------------

def run_ingest(force: bool = False) -> dict:
    """Liest das Archiv ein (nur geänderte Dateien, außer force). Läuft bereits ein Import, wird STATUS geliefert."""
    if not _run_lock.acquire(blocking=False):
        return STATUS
    summary = {"new": 0, "updated": 0, "unchanged": 0, "removed": 0, "errors": 0}
    try:
        STATUS.update(running=True, total=0, done=0, current="", errors=[], started_on=_now(),
                      finished_on=None, summary=summary)
        store.init()
        root = Path(config.ARCHIVE_DIR)
        if not root.is_dir():
            STATUS["errors"].append(f"{root}: Archivverzeichnis nicht gefunden")
            return STATUS
        files = _walk(root)
        STATUS["total"] = len(files)
        seen = set()
        for path in files:
            rel_path = path.relative_to(root).as_posix()
            seen.add(rel_path)
            STATUS["current"] = rel_path
            try:
                st = path.stat()
                modified_on = datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
                prev = store.document_by_path(rel_path)
                sha = None
                if prev and not force and prev.get("status") != "fehler":
                    if prev["size"] == st.st_size and prev["modified_on"] == modified_on:
                        summary["unchanged"] += 1
                        continue
                    sha = _sha256(path)
                    if sha == prev["sha256"]:
                        summary["unchanged"] += 1
                        continue
                meta = {"rel_path": rel_path, "project": _project(rel_path), "size": st.st_size,
                        "sha256": sha or _sha256(path), "modified_on": modified_on}
                try:
                    _process(path, rel_path, meta)
                except Exception as exc:
                    store.upsert_document(meta | {"kind": path.suffix.lower().lstrip("."), "title": path.stem,
                                                  "status": "fehler", "note": str(exc)[:500]})
                    raise
                summary["updated" if prev else "new"] += 1
            except Exception as exc:
                log.exception("Fehler bei %s", rel_path)
                STATUS["errors"].append(f"{rel_path}: {exc}")
            finally:
                STATUS["done"] += 1
        if files:  # leeres Archiv = vermutlich nicht eingebunden → nichts löschen
            for doc in store.list_documents():
                if doc["rel_path"] not in seen:
                    try:
                        store.delete_document(doc["id"])
                        summary["removed"] += 1
                    except Exception as exc:
                        STATUS["errors"].append(f"{doc['rel_path']}: Entfernen fehlgeschlagen ({exc})")
        STATUS["current"] = "DLP-Richtlinie an Gateway übertragen"
        if not push_policy():
            STATUS["errors"].append(f"Gateway: DLP-Richtlinie nicht übertragen ({_last_policy_error})")
        return STATUS
    except Exception as exc:
        log.exception("Import abgebrochen")
        STATUS["errors"].append(f"Import abgebrochen: {exc}")
        return STATUS
    finally:
        summary["errors"] = len(STATUS["errors"])
        STATUS.update(running=False, current="", finished_on=_now(), summary=summary)
        _run_lock.release()
