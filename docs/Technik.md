# Technische Dokumentation

## Architektur

```mermaid
flowchart LR
  B[Browser] --> E[edge / nginx]
  subgraph lan["Netz lan (ohne Internet)"]
    E --> A[app / FastAPI]
    A --> S[(SQL Server 2022)]
    A --> G[gateway]
    A --> L[llm-bridge / socat]
  end
  L --> M[Modell-Server auf dem Host]
  G --> I[Internet: Claude, Websuche]
```

| Dienst | Netz | Aufgabe |
| --- | --- | --- |
| `app` | nur `lan` | Indexierung, Suche, Wissensgraph, Chat, Oberfläche |
| `mssql` | nur `lan` | Dokumente, Abschnitte, Embeddings, Entitäten |
| `gateway` | `lan` + `egress` | Claude, Websuche, DLP, Protokoll |
| `llm-bridge` | `lan` + `egress` | leitet nur an den Modell-Server des Hosts weiter |
| `edge` | `lan` + `egress` | veröffentlicht die Oberfläche auf `127.0.0.1:8080` |

## Installation

Voraussetzungen: Docker Desktop und ein OpenAI-kompatibler Modell-Server auf Port 8000 des Hosts.
Entwickelt auf einem MacBook Pro (M1 Max, 64 GB) mit oMLX; voreingestellt sind die Modelle `Qwen4-35B-A3B-oQ4e-mtp` (Chat, Bildbeschreibung) und `bge-m3-mlx-fp16` (Embeddings).

```bash
cp .env.example .env
```

In `.env` setzen: `MSSQL_PASSWORD`, `DEMO_USERS` (mit eigenen Passwörtern), `SESSION_SECRET`, `GATEWAY_TOKEN`, bei Bedarf die Modellnamen.
Für Claude zusätzlich `ANTHROPIC_API_KEY`.
`CLAUDE_CODE_OAUTH_TOKEN` ist nur für die persönliche Nutzung des eigenen Abos gedacht.

```bash
# fiktives Demo-Archiv erzeugen
mkdir -p archive
docker compose run --rm --no-deps -v "$PWD/archive:/out" -v "$PWD/scripts:/scripts:ro" \
    app python /scripts/make_sample_archive.py /out

docker compose up -d --build
```

Dann http://localhost:8080 öffnen, als Administrator anmelden und das Archiv indexieren.

Ein eigenes Archiv wird über `ARCHIVE_HOST_DIR` schreibgeschützt eingebunden (Aufbau `<Projekt>/…/Datei`).

## Von der Datei zur Antwort

1. **Extraktion:** PDF, DOCX, DXF, IFC, Bilder, Text und E-Mail. DWG nur, wenn `dwg2dxf` im Container verfügbar ist.
2. **Abschnitte:** etwa 1200 Zeichen mit Überlappung, jeweils mit Kopfzeile `[Projekt | Pfad | Seite]`.
3. **Entitäten:** per Regeln (Zeichnungsnummern, Räume, Normen, Firmen, Projekt), optional per Sprachmodell (`ENTITY_LLM`).
4. **Suche:** Kosinus-Ähnlichkeit und BM25, zusammengeführt per Reciprocal Rank Fusion, erweitert um Dokumente mit gemeinsamen Entitäten.
5. **Antwort:** nur aus den nummerierten Quellen. Eine Antwort ohne Beleg gilt als „keine Antwort“.

## Datenschutz-Konzept

1. **Netztrennung:** `app` und `mssql` hängen nur an einem internen Docker-Netz.
2. **Ein Ausgang:** Claude und Websuche laufen ausschließlich über das Gateway.
3. **DLP:** Sperrliste aus Entitäten und Projektordnern, dazu Fingerabdrücke über je acht aufeinanderfolgende Wörter.
4. **Protokoll:** Frontier-Anfragen und Websuchen stehen samt Entscheidung in `data/gateway/audit.jsonl`.
5. **Freigaben:** Die Rechte werden serverseitig geprüft, die Oberfläche blendet nur aus.

Ordner mit dem Präfix `Referenz_` gelten als öffentlich und sind von der DLP ausgenommen.

## Entscheidungen

| Entscheidung | Verworfen | Grund |
| --- | --- | --- |
| Jede Frage geht zuerst ans lokale Archiv | zuerst Claude fragen | jede Frage würde das Büro verlassen, und fehlendes Wissen erkennt Claude nicht zuverlässig |
| SQL Server 2022, Vektoren als `VARBINARY`, Suche in Python | SQL Server 2025 | 2025 stürzt unter Rosetta auf Apple Silicon ab (AVX) |
| Modelle nativ auf dem Host | Modelle in Docker | Zugriff auf die Metal-GPU |
| Eigener Markdown-Renderer, Mermaid lokal | CDN | zur Laufzeit keine externen Aufrufe aus der Oberfläche |

Für SQL Server 2025 gibt es mit `MSSQL_NATIVE_VECTOR=true` einen Codepfad mit nativem `VECTOR`-Typ; er ist **ungetestet**.

## Prüfen

```bash
./scripts/leak-test.sh   # Stack muss laufen, Archiv indexiert
```

Geprüft wird: Die App erreicht das Internet nicht, der Modell-Server ist erreichbar, eine Claude-Anfrage mit Archivtext wird blockiert.
Sicherheitsregeln prüfen die Tests in `tests/` (mit `pytest`, je Dienst mit dessen `requirements.txt`):

```bash
PYTHONPATH=gateway pytest tests/test_gateway.py
PYTHONPATH=app DATA_DIR=/tmp/archiv pytest tests/test_app.py
```

Ein Linter ist nicht eingerichtet.

## Bekannte Grenzen

- **DLP:** Umschreibungen und kurze Zitate unter acht Wörtern werden von den Fingerabdrücken nicht erkannt. Personen und Adressen stehen nur mit `ENTITY_LLM=true` automatisch auf der Sperrliste. Reicht `MAX_FINGERPRINTS` nicht für das ganze Archiv, sperrt das Gateway alle Anfragen nach außen.
- **Rechte:** keine Prüfung pro Dokument, Anmeldung nur mit Test-Zugängen.
- **Protokoll:** Die App übergibt dem Gateway keinen Benutzernamen; wer angefragt hat, steht nur als Zählung im Nutzungsprotokoll.
- **Suche ohne SQL Server 2025:** Alle Vektoren liegen im Arbeitsspeicher der App.
- **Websuche:** Wann sie angeboten wird, entscheidet eine bewusst einfache Regel.

## Für den Echtbetrieb wäre nötig

Single Sign-on über Active Directory, Dateirechte pro Dokument, Tests, lizenzierte Datenbank, DWG-Konvertierung und eine fachliche Prüfung der DLP.
