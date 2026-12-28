"""Datenhaltung in Microsoft SQL Server: Metadaten, Entitäten und Vektoren.

Vektorspeicherung – zwei Varianten, umschaltbar über MSSQL_NATIVE_VECTOR:
  * SQL Server 2025 (Produktion, MSSQL_NATIVE_VECTOR=true): Spalte chunks.embedding vom Typ VECTOR(dim),
    Ähnlichkeitssuche direkt in der Datenbank mit VECTOR_DISTANCE('cosine', ...).
  * SQL Server 2022 (Demo, Standard): kein VECTOR-Typ. Die Embeddings liegen als VARBINARY(MAX)
    (float32, Little Endian) in chunks.embedding; die Kosinus-Suche läuft mit numpy über eine
    zwischengespeicherte, normierte Matrix im Speicher der App.
"""

import hashlib
import json
import logging
import os
import re
import unicodedata
import threading
import time
from contextlib import contextmanager
from datetime import datetime

import numpy as np
import pymssql

from . import llm

log = logging.getLogger(__name__)

MSSQL_HOST = os.environ.get("MSSQL_HOST", "mssql")
MSSQL_PORT = int(os.environ.get("MSSQL_PORT", "1433"))
MSSQL_USER = os.environ.get("MSSQL_USER", "sa")
MSSQL_PASSWORD = os.environ.get("MSSQL_PASSWORD", "")
MSSQL_DATABASE = os.environ.get("MSSQL_DATABASE", "archiv")
INIT_WAIT_SECONDS = 120
# true = SQL Server 2025 mit nativem VECTOR-Typ; false = SQL Server 2022 mit VARBINARY + numpy
NATIVE_VECTOR = os.environ.get("MSSQL_NATIVE_VECTOR", "false").strip().lower() == "true"

_schema_lock = threading.Lock()
_dim: int | None = None  # Vektordimension, sobald die Tabelle chunks existiert

# Matrix-Zwischenspeicher für die Suche ohne nativen VECTOR-Typ (SQL Server 2022)
_cache_lock = threading.Lock()
_version = 0  # wird bei jeder Änderung an chunks erhöht
_cache: dict = {"version": -1, "ids": None, "docs": None, "mat": None}

_SCHEMA = [
    """IF OBJECT_ID('dbo.settings', 'U') IS NULL
       CREATE TABLE dbo.settings ([key] NVARCHAR(100) PRIMARY KEY, [value] NVARCHAR(400))""",
    """IF OBJECT_ID('dbo.documents', 'U') IS NULL
       CREATE TABLE dbo.documents (
           id INT IDENTITY(1,1) PRIMARY KEY,
           rel_path NVARCHAR(800) NOT NULL CONSTRAINT uq_documents_rel_path UNIQUE,
           kind NVARCHAR(50), title NVARCHAR(MAX), project NVARCHAR(400), [size] BIGINT,
           sha256 NVARCHAR(64), modified_on NVARCHAR(32), ingested_on NVARCHAR(32),
           [status] NVARCHAR(20), note NVARCHAR(MAX), n_chunks INT NOT NULL DEFAULT 0)""",
    """IF OBJECT_ID('dbo.entities', 'U') IS NULL
       CREATE TABLE dbo.entities (
           id INT IDENTITY(1,1) PRIMARY KEY, [type] NVARCHAR(50) NOT NULL,
           [name] NVARCHAR(400) NOT NULL, norm NVARCHAR(400) NOT NULL,
           CONSTRAINT uq_entities_type_norm UNIQUE ([type], norm))""",
    """IF OBJECT_ID('dbo.doc_entities', 'U') IS NULL
       CREATE TABLE dbo.doc_entities (
           doc_id INT NOT NULL, entity_id INT NOT NULL, [count] INT NOT NULL,
           CONSTRAINT pk_doc_entities PRIMARY KEY (doc_id, entity_id))""",
    """IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_doc_entities_entity')
       CREATE INDEX ix_doc_entities_entity ON dbo.doc_entities (entity_id)""",
]


# --- Fingerabdrücke (identisch im Gateway) -------------------------------------------------

def normalize_text(text):
    """Vergleichsform für die DLP (muss exakt der Funktion im Gateway entsprechen)."""
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")  # unsichtbare Zeichen
    return re.sub(r"[\s_\-]+", " ", text.casefold()).strip()


def contains_term(text, term):
    t = normalize_text(term)
    return bool(t) and re.search(rf"(?<!\w){re.escape(t)}(?!\w)", normalize_text(text)) is not None


# Wörter in Projektordnern, die allein nichts über das Projekt verraten
GENERIC_PROJECT_WORDS = {"wohnanlage", "wohnhaus", "neubau", "umbau", "sanierung", "anbau", "erweiterung",
                         "projekt", "schule", "kindergarten", "gebäude", "training"}


def project_terms(folder):
    """Sperrbegriffe aus einem Ordnernamen: ganz, ohne Nummer und die kennzeichnenden Wörter."""
    words = [w for w in re.split(r"[\s_\-]+", folder) if w]
    name = [w for w in words if not w.isdigit()]
    parts = [w for w in name if len(w) >= 5 and w.casefold() not in GENERIC_PROJECT_WORDS]
    return [folder, " ".join(name), *parts]


def normalize_tokens(text): return re.sub(r"[^\w]+", " ", normalize_text(text)).split()


def shingles(text, n=8): t = normalize_tokens(text); return {" ".join(t[i:i+n]) for i in range(len(t)-n+1)}


def fingerprint(shingle): return hashlib.sha256(shingle.encode("utf-8")).hexdigest()[:16]


# --- Verbindung und Hilfsfunktionen ---------------------------------------------------------

def _connect(database: str, autocommit: bool = False):
    return pymssql.connect(server=MSSQL_HOST, port=MSSQL_PORT, user=MSSQL_USER, password=MSSQL_PASSWORD,
                           database=database, autocommit=autocommit, login_timeout=5, charset="UTF-8")


@contextmanager
def _db():
    """Eigene Verbindung je Aufruf (threadsicher); Commit bei Erfolg, sonst Rollback."""
    conn = _connect(MSSQL_DATABASE)
    try:
        yield conn.cursor(as_dict=True)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _rows(sql: str, args: tuple = ()) -> list[dict]:
    with _db() as cur:
        cur.execute(sql, args or None)
        return list(cur.fetchall())


def _one(sql: str, args: tuple = ()) -> dict | None:
    rows = _rows(sql, args)
    return rows[0] if rows else None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _int_list(ids) -> str:
    return ",".join(str(int(i)) for i in ids)


def _vec(v: list[float]) -> str:
    return json.dumps([float(x) for x in v], separators=(",", ":"))


def _chunks_dim() -> int | None:
    """Liefert die Vektordimension, falls die Tabelle chunks bereits existiert."""
    global _dim
    if _dim is None:
        row = _one("SELECT [value] FROM dbo.settings WHERE [key] = 'embed_dim'")
        if row and _one("SELECT OBJECT_ID('dbo.chunks', 'U') AS oid")["oid"] is not None:
            _dim = int(row["value"])
    return _dim


def _ensure_chunks(dim: int) -> int:
    """Legt die Tabelle chunks beim ersten Embedding an (VECTOR(dim) bzw. VARBINARY(MAX))."""
    global _dim
    with _schema_lock:
        existing = _chunks_dim()
        if existing:
            if existing != dim:
                raise ValueError(f"Vektordimension {dim} passt nicht zur Tabelle chunks ({existing})")
            return existing
        # SQL Server 2025: VECTOR(dim); SQL Server 2022: float32-Bytes in VARBINARY(MAX)
        col = f"VECTOR({int(dim)})" if NATIVE_VECTOR else "VARBINARY(MAX)"
        with _db() as cur:
            cur.execute(f"""IF OBJECT_ID('dbo.chunks', 'U') IS NULL
                CREATE TABLE dbo.chunks (
                    id INT IDENTITY(1,1) PRIMARY KEY, doc_id INT NOT NULL, page INT NULL,
                    [text] NVARCHAR(MAX) NOT NULL, embedding {col} NOT NULL)""")
            cur.execute("""IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_chunks_doc')
                CREATE INDEX ix_chunks_doc ON dbo.chunks (doc_id)""")
            cur.execute("DELETE FROM dbo.settings WHERE [key] = 'embed_dim'")
            cur.execute("INSERT INTO dbo.settings ([key], [value]) VALUES ('embed_dim', %s)", (str(int(dim)),))
        _dim = int(dim)
        return _dim


def _invalidate() -> None:
    global _version
    with _cache_lock:
        _version += 1


def _blob(v: list[float]) -> bytes:
    return np.asarray(v, dtype="<f4").tobytes()


def _matrix() -> dict:
    """Lädt alle Embeddings als normierte Matrix (nur neu, wenn sich chunks geändert hat)."""
    with _cache_lock:
        if _cache["version"] == _version:
            return _cache
        version = _version
    ids, docs, vecs = [], [], []
    postings: dict[str, dict[int, int]] = {}
    lengths = []
    conn = _connect(MSSQL_DATABASE)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, doc_id, embedding, [text] FROM dbo.chunks")
        for cid, did, emb, text in cur:
            row = len(ids)
            ids.append(cid)
            docs.append(did)
            vecs.append(np.frombuffer(emb, dtype="<f4"))
            toks = _kw_tokens(text or "")
            lengths.append(len(toks))
            for t in toks:
                p = postings.setdefault(t, {})
                p[row] = p.get(row, 0) + 1
    finally:
        conn.close()
    mat = np.vstack(vecs) if vecs else np.zeros((0, _dim or 1), dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = mat / np.where(norms == 0, 1, norms)
    with _cache_lock:
        _cache.update(version=version, ids=np.asarray(ids, dtype=np.int64),
                      docs=np.asarray(docs, dtype=np.int64), mat=mat,
                      postings=postings, lengths=np.asarray(lengths, dtype=np.float32))
        return _cache


def _kw_tokens(text: str) -> list[str]:
    """Wörter für die Stichwortsuche (klein geschrieben, ab 3 Zeichen; Zahlen ab 1 Zeichen)."""
    return [t for t in normalize_tokens(text) if len(t) >= 3 or t.isdigit()]


def _bm25(c: dict, query: str) -> np.ndarray:
    """BM25-Stichwortbewertung aller Abschnitte (ergänzt die Vektorsuche bei exakten Begriffen,
    z. B. Paragraphen, Normnummern, Fachwörtern)."""
    n = len(c["ids"])
    scores = np.zeros(n, dtype=np.float32)
    if not n:
        return scores
    avg = float(c["lengths"].mean()) or 1.0
    k1, b = 1.2, 0.75
    for t in set(_kw_tokens(query)):
        p = c["postings"].get(t)
        if not p:
            continue
        idf = np.log(1 + (n - len(p) + 0.5) / (len(p) + 0.5))
        rows = np.fromiter(p.keys(), dtype=np.int64)
        tf = np.fromiter(p.values(), dtype=np.float32)
        dl = c["lengths"][rows]
        scores[rows] += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * dl / avg))
    return scores


def _delete_chunks(cur, doc_id: int) -> None:
    if _chunks_dim():
        cur.execute("DELETE FROM dbo.chunks WHERE doc_id = %s", (int(doc_id),))


_CLEAN_ENTITIES = "DELETE e FROM dbo.entities e WHERE NOT EXISTS (SELECT 1 FROM dbo.doc_entities de WHERE de.entity_id = e.id)"


# --- Öffentliche Schnittstelle --------------------------------------------------------------

def init() -> None:
    """Wartet auf den SQL Server (max. ~120 s), legt Datenbank und Tabellen an."""
    if not re.fullmatch(r"[A-Za-z0-9_]+", MSSQL_DATABASE):
        raise ValueError(f"Ungültiger Datenbankname: {MSSQL_DATABASE}")
    deadline, last = time.monotonic() + INIT_WAIT_SECONDS, None
    while True:
        try:
            conn = _connect("master", autocommit=True)
            break
        except Exception as exc:
            last = exc
            if time.monotonic() > deadline:
                raise RuntimeError(f"SQL Server nicht erreichbar ({MSSQL_HOST}:{MSSQL_PORT}): {last}") from exc
            log.info("Warte auf SQL Server %s:%s …", MSSQL_HOST, MSSQL_PORT)
            time.sleep(3)
    try:
        cur = conn.cursor()
        cur.execute(f"IF DB_ID(N'{MSSQL_DATABASE}') IS NULL CREATE DATABASE [{MSSQL_DATABASE}]")
    finally:
        conn.close()
    with _db() as cur:
        for stmt in _SCHEMA:
            cur.execute(stmt)
    _chunks_dim()


def upsert_document(meta: dict) -> int:
    """Legt ein Dokument an oder aktualisiert es; liefert die Dokument-ID."""
    m = {k: meta.get(k) for k in ("rel_path", "kind", "title", "project", "size", "sha256",
                                   "modified_on", "status", "note")}
    vals = (m["kind"], m["title"], m["project"], m["size"], m["sha256"], m["modified_on"], _now(),
            m["status"], m["note"])
    with _db() as cur:
        cur.execute("""UPDATE dbo.documents WITH (UPDLOCK, SERIALIZABLE)
                       SET kind=%s, title=%s, project=%s, [size]=%s, sha256=%s, modified_on=%s,
                           ingested_on=%s, [status]=%s, note=%s
                       WHERE rel_path=%s""", vals + (m["rel_path"],))
        if cur.rowcount == 0:
            cur.execute("""INSERT INTO dbo.documents (kind, title, project, [size], sha256, modified_on,
                               ingested_on, [status], note, rel_path)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""", vals + (m["rel_path"],))
        cur.execute("SELECT id FROM dbo.documents WHERE rel_path=%s", (m["rel_path"],))
        return int(cur.fetchone()["id"])


def document_by_path(rel_path) -> dict | None:
    return _one("SELECT * FROM dbo.documents WHERE rel_path=%s", (rel_path,))


def get_document(doc_id) -> dict | None:
    return _one("SELECT * FROM dbo.documents WHERE id=%s", (int(doc_id),))


def list_documents() -> list[dict]:
    return _rows("SELECT * FROM dbo.documents ORDER BY project, rel_path")


def replace_chunks(doc_id: int, chunks: list[dict]) -> int:
    """Ersetzt alle Textabschnitte eines Dokuments samt Vektoren; liefert die Anzahl."""
    chunks = [c for c in chunks if (c.get("text") or "").strip()]
    vectors = llm.embed([c["text"] for c in chunks], kind="document") if chunks else []
    dim = _ensure_chunks(len(vectors[0])) if vectors else _chunks_dim()
    with _db() as cur:
        _delete_chunks(cur, doc_id)
        if chunks and NATIVE_VECTOR:  # SQL Server 2025: JSON-Array in VECTOR(dim) umwandeln
            cur.executemany(
                f"INSERT INTO dbo.chunks (doc_id, page, [text], embedding) VALUES (%s, %s, %s, CAST(%s AS VECTOR({dim})))",
                [(int(doc_id), c.get("page"), c["text"], _vec(v)) for c, v in zip(chunks, vectors)])
        elif chunks:  # SQL Server 2022: float32-Bytes
            cur.executemany("INSERT INTO dbo.chunks (doc_id, page, [text], embedding) VALUES (%s, %s, %s, %s)",
                            [(int(doc_id), c.get("page"), c["text"], _blob(v)) for c, v in zip(chunks, vectors)])
        cur.execute("UPDATE dbo.documents SET n_chunks=%s WHERE id=%s", (len(chunks), int(doc_id)))
    _invalidate()
    return len(chunks)


def replace_entities(doc_id: int, entities: list[dict]) -> None:
    """Ersetzt die Entitäten eines Dokuments; doppelte Nennungen werden gezählt."""
    counts: dict[tuple[str, str], list] = {}
    for e in entities:
        typ = _norm(e.get("type", ""))[:50]
        name = re.sub(r"\s+", " ", str(e.get("name", "")).strip())[:400]
        if typ and name:
            counts.setdefault((typ, _norm(name)), [name, 0])[1] += 1
    with _db() as cur:
        cur.execute("DELETE FROM dbo.doc_entities WHERE doc_id=%s", (int(doc_id),))
        for (typ, norm), (name, n) in counts.items():
            cur.execute("""SET NOCOUNT ON;
                           IF NOT EXISTS (SELECT 1 FROM dbo.entities WITH (UPDLOCK, HOLDLOCK) WHERE [type]=%s AND norm=%s)
                               INSERT INTO dbo.entities ([type], [name], norm) VALUES (%s, %s, %s);
                           SELECT id FROM dbo.entities WHERE [type]=%s AND norm=%s""",
                        (typ, norm, typ, name, norm, typ, norm))
            eid = cur.fetchone()["id"]
            cur.execute("INSERT INTO dbo.doc_entities (doc_id, entity_id, [count]) VALUES (%s, %s, %s)",
                        (int(doc_id), eid, n))
        cur.execute(_CLEAN_ENTITIES)


def delete_document(doc_id) -> None:
    """Entfernt ein Dokument mit Abschnitten, Vektoren und Entitätszuordnungen."""
    with _db() as cur:
        _delete_chunks(cur, doc_id)
        cur.execute("DELETE FROM dbo.doc_entities WHERE doc_id=%s", (int(doc_id),))
        cur.execute("DELETE FROM dbo.documents WHERE id=%s", (int(doc_id),))
        cur.execute(_CLEAN_ENTITIES)
    _invalidate()


def search(query: str, top_k: int = 8, doc_ids: list[int] | None = None) -> list[dict]:
    """Semantische Suche (exakte Kosinus-Distanz) über alle Abschnitte, optional auf Dokumente beschränkt."""
    dim = _chunks_dim()
    if not dim:
        return []
    vec = llm.embed([query], kind="query")[0]
    if not NATIVE_VECTOR:
        return _search_numpy(vec, top_k, doc_ids, query)
    # SQL Server 2025: exakte Kosinus-Distanz direkt in der Datenbank
    where = f"WHERE c.doc_id IN ({_int_list(doc_ids)})" if doc_ids else ""
    rows = _rows(f"""
        SELECT TOP ({int(top_k)}) c.id AS chunk_id, c.doc_id, c.page, c.[text],
               d.rel_path, d.title, d.kind, d.project,
               VECTOR_DISTANCE('cosine', c.embedding, CAST(%s AS VECTOR({dim}))) AS dist
        FROM dbo.chunks c JOIN dbo.documents d ON d.id = c.doc_id
        {where}
        ORDER BY dist""", (_vec(vec),))
    return [{"chunk_id": r["chunk_id"], "doc_id": r["doc_id"], "page": r["page"], "text": r["text"],
             "score": 1.0 - float(r["dist"]), "rel_path": r["rel_path"], "title": r["title"],
             "kind": r["kind"], "project": r["project"]} for r in rows]


def _search_numpy(vec: list[float], top_k: int, doc_ids: list[int] | None, query: str = "") -> list[dict]:
    """SQL Server 2022: hybride Suche – Kosinus-Ähnlichkeit (Matrixprodukt) und BM25-Stichwortsuche,
    zusammengeführt per Reciprocal Rank Fusion; danach Texte in einer Abfrage nachladen."""
    c = _matrix()
    if c["mat"] is None or not len(c["ids"]):
        return []
    q = np.asarray(vec, dtype=np.float32)
    q = q / (np.linalg.norm(q) or 1.0)
    dense = c["mat"] @ q
    sparse = _bm25(c, query) if query else np.zeros_like(dense)
    if doc_ids:
        mask = np.isin(c["docs"], [int(d) for d in doc_ids])
        dense = np.where(mask, dense, -np.inf)
        sparse = np.where(mask, sparse, -np.inf)
    pool = min(max(50, int(top_k) * 5), len(dense))

    def ranks(s: np.ndarray, require_positive: bool) -> dict[int, int]:
        idx = np.argpartition(-s, pool - 1)[:pool]
        idx = idx[np.argsort(-s[idx])]
        ok = [i for i in idx if np.isfinite(s[i]) and (s[i] > 0 or not require_positive)]
        return {int(i): r for r, i in enumerate(ok)}

    fused: dict[int, float] = {}
    for rk in (ranks(dense, False), ranks(sparse, True)):
        for i, r in rk.items():
            fused[i] = fused.get(i, 0.0) + 1.0 / (60 + r)
    top = sorted(fused, key=lambda i: -fused[i])[: int(top_k)]
    if not top:
        return []
    # Angezeigter Wert: Kosinus-Ähnlichkeit (verständlicher als der RRF-Wert); Reihenfolge nach RRF
    order = {int(c["ids"][i]): n for n, i in enumerate(top)}
    score_by_id = {int(c["ids"][i]): float(dense[i]) if np.isfinite(dense[i]) else 0.0 for i in top}
    rows = _rows(f"""
        SELECT c.id AS chunk_id, c.doc_id, c.page, c.[text], d.rel_path, d.title, d.kind, d.project
        FROM dbo.chunks c JOIN dbo.documents d ON d.id = c.doc_id
        WHERE c.id IN ({_int_list(score_by_id)})""")
    hits = [{"chunk_id": r["chunk_id"], "doc_id": r["doc_id"], "page": r["page"], "text": r["text"],
             "score": score_by_id[r["chunk_id"]], "rel_path": r["rel_path"], "title": r["title"],
             "kind": r["kind"], "project": r["project"]} for r in rows]
    return sorted(hits, key=lambda h: order[h["chunk_id"]])


def related_documents(doc_id: int, limit: int = 10) -> list[dict]:
    """Dokumente mit gemeinsamen Entitäten, sortiert nach Anzahl der Gemeinsamkeiten."""
    rows = _rows("""
        SELECT d.id AS doc_id, d.title, d.rel_path, d.kind, d.project, e.[name]
        FROM dbo.doc_entities a
        JOIN dbo.doc_entities b ON b.entity_id = a.entity_id AND b.doc_id <> a.doc_id
        JOIN dbo.entities e ON e.id = a.entity_id
        JOIN dbo.documents d ON d.id = b.doc_id
        WHERE a.doc_id = %s AND e.[type] <> 'datum'
        ORDER BY d.id, a.[count] DESC""", (int(doc_id),))
    out: dict[int, dict] = {}
    for r in rows:
        item = out.setdefault(r["doc_id"], {k: r[k] for k in ("doc_id", "title", "rel_path", "kind", "project")}
                              | {"shared": [], "score": 0})
        item["score"] += 1
        if len(item["shared"]) < 8:
            item["shared"].append(r["name"])
    return sorted(out.values(), key=lambda x: (-x["score"], x["rel_path"]))[:limit]


def graph_expand(doc_ids: list[int], limit: int = 5) -> list[int]:
    """Weitere Dokument-IDs, die die meisten Entitäten mit den gegebenen Dokumenten teilen."""
    if not doc_ids:
        return []
    ids = _int_list(doc_ids)
    rows = _rows(f"""
        SELECT TOP ({int(limit)}) b.doc_id, COUNT(DISTINCT b.entity_id) AS n
        FROM dbo.doc_entities a
        JOIN dbo.doc_entities b ON b.entity_id = a.entity_id
        JOIN dbo.entities e ON e.id = a.entity_id
        WHERE a.doc_id IN ({ids}) AND b.doc_id NOT IN ({ids}) AND e.[type] <> 'datum'
        GROUP BY b.doc_id ORDER BY n DESC, b.doc_id""")
    return [r["doc_id"] for r in rows]


def entities_for_document(doc_id) -> list[dict]:
    return _rows("""SELECT e.[type] AS [type], e.[name] AS [name], de.[count] AS [count]
                    FROM dbo.doc_entities de JOIN dbo.entities e ON e.id = de.entity_id
                    WHERE de.doc_id = %s ORDER BY e.[type], de.[count] DESC, e.[name]""", (int(doc_id),))


def blocklist_terms() -> list[str]:
    """Schutzwürdige Begriffe für die DLP-Prüfung im Gateway."""
    # Öffentliche Referenzsammlungen (Ordner "Referenz_*": Gesetze, Software-Handbücher) sind nicht schutzwürdig.
    names = [r["name"] for r in _rows(
        "SELECT DISTINCT e.[name] FROM dbo.entities e "
        "JOIN dbo.doc_entities de ON de.entity_id = e.id JOIN dbo.documents d ON d.id = de.doc_id "
        "WHERE e.[type] IN ('projekt','person','firma','adresse','bauherr') AND d.project NOT LIKE 'Referenz[_]%'")]
    names += [t for r in _rows(
        "SELECT DISTINCT project FROM dbo.documents WHERE project <> '' AND project NOT LIKE 'Referenz[_]%'")
        for t in project_terms(r["project"])]
    # Von der IT gepflegte zusätzliche Sperrbegriffe (Administration)
    from app import admin
    names += admin.load_settings().get("extra_blocklist", [])
    seen, out = set(), []
    for n in names:
        n = (n or "").strip()
        if len(n) >= 3 and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


MAX_FINGERPRINTS = int(os.environ.get("MAX_FINGERPRINTS", "2000000"))


def fingerprints(max_count: int = MAX_FINGERPRINTS) -> tuple[list[str], bool]:
    """Shingle-Fingerabdrücke aller Abschnittstexte und ob sie vollständig sind."""
    out: set[str] = set()
    if not _chunks_dim():
        return [], True
    conn = _connect(MSSQL_DATABASE)
    try:
        cur = conn.cursor()
        # Öffentliche Referenztexte nicht sperren (Gesetzeszitate an das Frontier-Modell sind erlaubt).
        cur.execute("SELECT c.[text] FROM dbo.chunks c JOIN dbo.documents d ON d.id = c.doc_id "
                    "WHERE d.project NOT LIKE 'Referenz[_]%'")
        for (text,) in cur:
            for s in shingles(text or ""):
                out.add(fingerprint(s))
                if len(out) > max_count:
                    return sorted(out), False
    finally:
        conn.close()
    return sorted(out), True


def stats() -> dict:
    one = lambda sql: _one(sql)["n"]
    return {
        "documents": one("SELECT COUNT(*) AS n FROM dbo.documents"),
        "chunks": one("SELECT COUNT(*) AS n FROM dbo.chunks") if _chunks_dim() else 0,
        "entities": one("SELECT COUNT(*) AS n FROM dbo.entities"),
        "by_kind": {r["kind"]: r["n"] for r in _rows("SELECT kind, COUNT(*) AS n FROM dbo.documents GROUP BY kind")},
        "by_status": {r["status"]: r["n"] for r in
                      _rows("SELECT [status], COUNT(*) AS n FROM dbo.documents GROUP BY [status]")},
    }
