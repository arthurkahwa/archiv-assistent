"""Chat-Logik: lokale RAG-Antworten, freigegebene Websuche und Frontier-Weiterleitung."""

import json
import re

import httpx

from app import config, llm, store

MARKER = "[[KEINE_ANTWORT]]"
LOCAL_HISTORY_TURNS = 6
FRONTIER_HISTORY_TURNS = 10

SYSTEM_LOCAL = (
    "Du bist der Archiv-Assistent eines Architekturbüros. Antworte immer auf Deutsch, sachlich und knapp.\n"
    "Regeln:\n"
    "1. Antworte ausschließlich auf Grundlage der nummerierten Quellen. Erfinde nichts.\n"
    "2. Belege jede Aussage mit der Quellenangabe in eckigen Klammern, z. B. [Q1] oder [Q2][Q3].\n"
    "3. Wenn Dokumente zusammenhängen (gleicher Raum, gleicher Plan, gleiches Material, gleiche Firma "
    "in verschiedenen Dateien), weise darauf in einem kurzen Absatz mit der Überschrift **Querverweise** hin.\n"
    "Du darfst Markdown verwenden (Tabellen, Listen) und, wenn es Abläufe oder Zusammenhänge verdeutlicht, "
    "ein Diagramm in einem ```mermaid-Codeblock.\n"
    f"4. Wenn die Quellen die Frage nicht beantworten, antworte exakt mit der Markierung {MARKER} "
    "gefolgt von genau einem Satz, was fehlt."
)

SYSTEM_WEB = (
    "Du bist der Archiv-Assistent eines Architekturbüros. Antworte immer auf Deutsch, sachlich und knapp.\n"
    "Du erhältst lokale Archivquellen [Q..] und Internetquellen [W..]. Beantworte die Frage aus beiden, "
    "belege jede Aussage mit [Q1] bzw. [W1] und kennzeichne klar, was aus dem Archiv und was aus dem "
    "Internet stammt. Erfinde nichts; wenn auch die Webquellen nicht reichen, sage das offen."
)

SYSTEM_QUERIES = (
    "Erzeuge 2 bis 3 kurze, allgemeine Suchanfragen auf Deutsch für eine Internetsuche. "
    "Verwende NUR Produkte, Materialien, Normen, Vorschriften und Fachbegriffe. "
    "Verwende KEINE Projektnamen, Bauherren, Kundennamen, Adressen, Personen oder Firmeninterna. "
    'Antworte nur mit einer JSON-Liste von Zeichenketten, z. B. ["DIN 4109 Schallschutz Trennwand"].'
)


_CITATION = re.compile(r"\[Q\d+\]")


def needs_web(answer: str, hits: list[dict]) -> bool:
    """Entscheidet, ob das Archiv die Frage NICHT beantwortet hat (dann Websuche/Claude anbieten).

    Eskalationslogik bewusst einfach und isoliert:
      - keine Treffer oder Markierung [[KEINE_ANTWORT]] → keine Antwort
      - Antwort ohne jeden Quellenbeleg [Qn] → keine Antwort (Regel 2 verlangt Belege)
      - Antwort mit Belegen gilt als beantwortet, auch wenn Teile fehlen
        (der Nutzer kann dann „Stattdessen Claude fragen“ wählen).
    """
    if MARKER in answer or not hits:
        return True
    if not _CITATION.search(answer):
        return True
    return False


def _trim_history(history: list[dict], turns: int) -> list[dict]:
    """Behält die letzten `turns` Wortwechsel (Nutzer + Assistent) mit gültigen Rollen."""
    clean = [
        {"role": h["role"], "content": str(h.get("content", ""))}
        for h in (history or [])
        if h.get("role") in ("user", "assistant") and h.get("content")
    ]
    return clean[-turns * 2:]


def _retrieve(question: str) -> list[dict]:
    """Vektorsuche plus Graph-Nachbarn (verwandte Dokumente) ohne Duplikate."""
    hits = store.search(question, config.TOP_K)
    seen = {h["chunk_id"] for h in hits}
    top_docs = list(dict.fromkeys(h["doc_id"] for h in hits))[:3]
    if top_docs:
        try:
            neighbours = [d for d in store.graph_expand(top_docs) if d not in top_docs]
            if neighbours:
                for h in store.search(question, 3, doc_ids=neighbours):
                    if h["chunk_id"] not in seen:
                        seen.add(h["chunk_id"])
                        hits.append(h)
        except Exception:
            pass  # Graph-Erweiterung ist optional
    return hits


def _local_sources(hits: list[dict]) -> tuple[str, list[dict]]:
    """Baut den Quellenblock [Q1].. für das Modell und die Quellenliste für die Oberfläche."""
    blocks, sources = [], []
    for i, h in enumerate(hits, 1):
        ref = f"Q{i}"
        page = f", Seite {h['page']}" if h.get("page") else ""
        blocks.append(f"[{ref}] {h.get('title') or h.get('rel_path')} ({h.get('rel_path')}{page})\n{h.get('text', '')}")
        sources.append({
            "ref": ref, "doc_id": h["doc_id"], "title": h.get("title"), "rel_path": h.get("rel_path"),
            "page": h.get("page"), "kind": h.get("kind"), "project": h.get("project"),
            "excerpt": (h.get("text") or "")[:300], "score": round(float(h.get("score") or 0), 3),
        })
    return "\n\n".join(blocks), sources


def _propose_queries(question: str) -> list[str]:
    """Lässt das lokale Modell generische Suchanfragen erzeugen und filtert gesperrte Begriffe."""
    try:
        raw = llm.chat([{"role": "system", "content": SYSTEM_QUERIES},
                        {"role": "user", "content": question}], temperature=0.1, max_tokens=200)
        match = re.search(r"\[.*\]", raw, re.S)
        queries = json.loads(match.group(0)) if match else []
    except Exception:
        queries = []
    try:
        blocked = [t for t in store.blocklist_terms() if t]
    except Exception:
        blocked = []
    result = []
    for q in queries:
        q = str(q).strip()
        if q and not any(store.contains_term(q, t) for t in blocked) and q not in result:
            result.append(q)
    return result[:3]


def answer_local(question: str, history: list[dict]) -> dict:
    """Beantwortet eine Frage ausschließlich aus dem lokalen Archiv mit dem lokalen Modell."""
    hits = _retrieve(question)
    context, sources = _local_sources(hits)
    messages = [{"role": "system", "content": SYSTEM_LOCAL}, *_trim_history(history, LOCAL_HISTORY_TURNS),
                {"role": "user", "content": f"Quellen:\n\n{context or '(keine Treffer)'}\n\nFrage: {question}"}]
    answer = llm.chat(messages) if hits else f"{MARKER} Im Archiv wurden keine passenden Dokumente gefunden."
    related = []
    if hits:
        try:
            related = store.related_documents(hits[0]["doc_id"], limit=5)[:5]
        except Exception:
            related = []
    offer = needs_web(answer, hits)
    queries = []
    if offer:
        answer = answer.replace(MARKER, "").strip() or "Keine Antwort im Archiv gefunden."
        queries = _propose_queries(question)
    return {"answer": answer, "sources": sources, "related": related,
            "offer_web": offer, "proposed_queries": queries}


def answer_with_web(question: str, queries: list[str], history: list[dict]) -> dict:
    """Führt die vom Nutzer freigegebene Websuche über das Gateway aus und antwortet lokal."""
    queries = [q.strip() for q in queries or [] if q and q.strip()]
    try:
        r = httpx.post(f"{config.GATEWAY_URL}/web/search",
                       json={"queries": queries, "max_results": 5, "fetch_pages": 3}, timeout=120)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        return {"answer": f"Die Websuche ist fehlgeschlagen: {exc}", "sources": [], "web_sources": [],
                "blocked_queries": []}
    hits = _retrieve(question)
    context, sources = _local_sources(hits)
    web_blocks, web_sources = [], []
    for r in [x for x in data.get("results", []) if not x.get("error")][:10]:
        ref = f"W{len(web_sources) + 1}"
        body = (r.get("content") or r.get("snippet") or "")[:2500]
        web_blocks.append(f"[{ref}] {r.get('title')} ({r.get('url')})\n{body}")
        web_sources.append({"ref": ref, "title": r.get("title"), "url": r.get("url"),
                            "snippet": (r.get("snippet") or "")[:300]})
    prompt = (f"Lokale Quellen:\n\n{context or '(keine)'}\n\n"
              f"Internetquellen:\n\n{chr(10).join(web_blocks) or '(keine)'}\n\nFrage: {question}")
    messages = [{"role": "system", "content": SYSTEM_WEB}, *_trim_history(history, LOCAL_HISTORY_TURNS),
                {"role": "user", "content": prompt}]
    answer = llm.chat(messages).replace(MARKER, "").strip()
    return {"answer": answer, "sources": sources, "web_sources": web_sources,
            "blocked_queries": data.get("blocked_queries", [])}


def answer_frontier(message: str, history: list[dict], model: str | None = None) -> dict:
    """Sendet NUR den Frontier-Verlauf und die neue Nachricht an das Gateway – nie Archivinhalte."""
    messages = [*_trim_history(history, FRONTIER_HISTORY_TURNS), {"role": "user", "content": message}]
    try:
        r = httpx.post(f"{config.GATEWAY_URL}/frontier/chat",
                       json={"messages": messages, "user": None, "model": model}, timeout=330)
    except httpx.HTTPError as exc:
        return {"error": f"Gateway nicht erreichbar: {exc}"}
    if r.status_code == 403:
        detail = _detail(r)
        detail = detail if isinstance(detail, dict) else {"reason": str(detail)}
        return {"blocked": True, "reason": detail.get("reason", "Vom Gateway blockiert"),
                "matches": detail.get("matches", [])}
    if r.status_code != 200:
        return {"error": f"Gateway-Fehler {r.status_code}: {_detail(r)}"}
    data = r.json()
    return {"answer": data.get("answer", ""), "model": data.get("model")}


def _detail(r: httpx.Response):
    """Liest das Feld `detail` einer Fehlerantwort, sonst den Rohtext."""
    try:
        return r.json().get("detail", r.text)
    except Exception:
        return r.text
