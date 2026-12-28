"""Zugriff auf die lokalen Modelle (oMLX für Chat, Vision und Embeddings) über OpenAI-kompatible HTTP-APIs."""

import base64
import io
import logging
import re

import httpx
from PIL import Image

from . import config

log = logging.getLogger(__name__)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_EMBED_BATCH = 32
_PREFIX = {"document": "search_document: ", "query": "search_query: "}


def _headers() -> dict:
    return {"Authorization": f"Bearer {config.LLM_API_KEY}"}


def _strip_think(text: str) -> str:
    """Entfernt <think>-Blöcke, auch einen nicht geschlossenen am Anfang."""
    text = _THINK_RE.sub("", text or "")
    if "</think>" in text:  # schließendes Tag ohne öffnendes (Vorlage hat <think> bereits gesetzt)
        text = text.split("</think>", 1)[1]
    if text.lstrip().lower().startswith("<think>"):  # nicht geschlossener Denkblock
        text = ""
    return text.strip()


def chat(messages: list[dict], temperature: float = 0.2, max_tokens: int = 1500) -> str:
    """Sendet eine Chat-Anfrage an das lokale Sprachmodell und liefert die bereinigte Antwort."""
    payload = {
        "model": config.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    r = httpx.post(f"{config.LLM_BASE_URL}/chat/completions", json=payload,
                   headers=_headers(), timeout=config.LLM_TIMEOUT)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"].get("content") or ""
    return _strip_think(content)


def embed(texts: list[str], kind: str = "document") -> list[list[float]]:
    """Berechnet Embeddings (Präfix je nach Art nur bei nomic-Modellen) in Stapeln zu 32 Texten."""
    prefix = _PREFIX.get(kind, "") if "nomic" in config.EMBED_MODEL else ""
    out: list[list[float]] = []
    for i in range(0, len(texts), _EMBED_BATCH):
        batch = [prefix + (t or " ") for t in texts[i:i + _EMBED_BATCH]]
        r = httpx.post(f"{config.EMBED_BASE_URL}/embeddings",
                       json={"model": config.EMBED_MODEL, "input": batch},
                       headers=_headers(), timeout=config.LLM_TIMEOUT)
        r.raise_for_status()
        data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        out.extend(d["embedding"] for d in data)
    return out


def _prepare_image(image_bytes: bytes) -> bytes:
    """Verkleinert das Bild auf max. 1600 px Kantenlänge und kodiert es als JPEG (Qualität 85)."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        img = img.convert("RGB")
        img.thumbnail((1600, 1600))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return buf.getvalue()


def describe_image(image_bytes: bytes, prompt: str, mime: str = "image/png") -> str:
    """Lässt das Vision-Modell ein Bild beschreiben."""
    try:
        data, mime = _prepare_image(image_bytes), "image/jpeg"
    except Exception as exc:  # Bild nicht lesbar – unverändert senden
        log.warning("Bild konnte nicht verkleinert werden: %s", exc)
        data = image_bytes
    url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": url}},
    ]}]
    return chat(messages, temperature=0.1, max_tokens=1200)


def health() -> dict:
    """Prüft die Erreichbarkeit beider Modell-Server."""
    result = {"llm": False, "embed": False, "detail": ""}
    details = []
    for key, base in (("llm", config.LLM_BASE_URL), ("embed", config.EMBED_BASE_URL)):
        try:
            r = httpx.get(f"{base}/models", headers=_headers(), timeout=5)
            result[key] = r.status_code == 200
            if not result[key]:
                details.append(f"{key}: HTTP {r.status_code}")
        except Exception as exc:
            details.append(f"{key}: nicht erreichbar ({type(exc).__name__})")
    result["detail"] = "; ".join(details) or "alle Modell-Server erreichbar"
    return result
