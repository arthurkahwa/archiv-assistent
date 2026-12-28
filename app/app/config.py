"""Zentrale Konfiguration der App (aus Umgebungsvariablen)."""

import os
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "ja"}


LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:8000/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B-oQ4e-mtp")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "local")

EMBED_BASE_URL = os.environ.get("EMBED_BASE_URL", "http://localhost:8000/v1")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "bge-m3-mlx-fp16")

VISION_ENABLED = _bool("VISION_ENABLED", True)
ENTITY_LLM = _bool("ENTITY_LLM", False)

GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://localhost:9000")

GATEWAY_TOKEN = os.environ.get("GATEWAY_TOKEN", "").strip()


def gateway_headers() -> dict:
    return {"X-Gateway-Token": GATEWAY_TOKEN}


ARCHIVE_DIR = Path(os.environ.get("ARCHIVE_DIR", "./archive"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))

CHUNK_SIZE = int(os.environ.get("CHUNK_SIZE", "1200"))
CHUNK_OVERLAP = int(os.environ.get("CHUNK_OVERLAP", "200"))
TOP_K = int(os.environ.get("TOP_K", "8"))

# Zeitlimit für Modellaufrufe in Sekunden (erstes Laden des Modells dauert lange)
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "600"))

DATA_DIR.mkdir(parents=True, exist_ok=True)
