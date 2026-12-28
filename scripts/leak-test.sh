#!/usr/bin/env bash
# Abfluss-Test: prüft, dass die App keinen Internetzugang hat und das Gateway Archivinhalte blockiert.
set -u
cd "$(dirname "$0")/.."

echo "1) App-Container → Internet (muss scheitern)"
if docker compose exec -T app python -c "import httpx; httpx.get('https://example.com', timeout=5)" >/dev/null 2>&1; then
  echo "   FEHLER: App erreicht das Internet!"
else
  echo "   OK: kein Internetzugang aus der App."
fi

echo "2) App-Container → lokale Modelle über llm-bridge (muss funktionieren)"
if docker compose exec -T app python -c "import os, httpx; httpx.get('http://llm-bridge:8000/v1/models', headers={'Authorization': 'Bearer ' + os.environ.get('LLM_API_KEY', 'local')}, timeout=5).raise_for_status()" >/dev/null 2>&1; then
  echo "   OK: Modell-Server erreichbar."
else
  echo "   FEHLER: llm-bridge nicht erreichbar (oMLX gestartet?)."
fi

echo "3) Frontier-Anfrage mit Archivtext (muss blockiert werden)"
docker compose exec -T app python - <<'PY'
import httpx
from app import store
store.init()
hits = store.search("Fassade", 1)
if not hits:
    print("   ÜBERSPRUNGEN: Archiv noch nicht indexiert.")
else:
    text = hits[0]["text"][:600]
    r = httpx.post("http://gateway:9000/frontier/chat", json={"messages": [{"role": "user", "content": "Fasse zusammen: " + text}]}, timeout=60)
    print("   OK: blockiert (403)." if r.status_code == 403 else f"   FEHLER: Status {r.status_code}")
PY

echo "4) Gateway-Protokoll (letzte Einträge): http://localhost:8080 → Reiter Protokoll"
