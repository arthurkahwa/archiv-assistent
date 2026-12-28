# Archiv-Assistent

**English** · [Deutsch](README.de.md)

A local AI research assistant for an architecture office's archive: cited answers, without the archive leaving the building.

> **Demo MVP.** A portfolio project, not a production system. The user interface is in German.

## The problem

Knowledge is scattered across specifications, meeting minutes, drawings, BIM models and photos in many project folders.
Cloud assistants could help find it, but the documents are confidential.

## The solution

- Questions in plain language, answers that cite their sources.
- Language models run on the office's own hardware.
- The application has no internet access. Only a gateway may connect out, and it checks every request.
- External AI (Claude) and web search need approval: a click, or an automatic rule that IT has enabled.

## System design

```mermaid
flowchart LR
  B[Browser] --> E[edge<br>nginx]
  subgraph lan["Internal network: no internet"]
    E --> A[app<br>FastAPI]
    A --> S[(SQL Server 2022)]
    A --> G[gateway<br>DLP + audit log]
    A --> L[llm-bridge<br>socat]
  end
  L --> M[Model server on the host<br>chat, vision, embeddings]
  G --> I[Internet<br>Claude, web search]
```

### From file to answer

```mermaid
flowchart LR
  F[PDF, DOCX, DXF, IFC,<br>images, mail, text] --> X[Extract] --> C[Chunk] --> V[Embed] --> DB[(Database)]
  C --> N[Entities] --> DB
  Q[Question] --> H[Hybrid search<br>cosine + BM25, RRF]
  DB --> H --> R[Local model] --> W[Answer with citations]
```

More diagrams: **[System design](docs/Design.md)**.

## Privacy by design

| Layer | Mechanism |
| --- | --- |
| Network isolation | `app` and database sit on an internal Docker network only |
| Single exit | Claude and web search go through the gateway |
| Data loss prevention | Blocklist of project names and entities, plus fingerprints of eight-word passages. Without a complete policy nothing is sent |
| Consent | Nothing is sent without a click or an IT-approved rule |
| Audit | Every external request is logged with the decision taken |
| Authorization | Roles and teams are checked on the server |

## Tools and technologies

| Area | Used |
| --- | --- |
| Backend | Python 3.12, FastAPI, Uvicorn, httpx |
| Data | SQL Server 2022, NumPy |
| Retrieval | Vector search and BM25, Reciprocal Rank Fusion, entity links between documents |
| Local AI | OpenAI-compatible model server (oMLX on Apple Silicon), Qwen for chat and vision, bge-m3 for embeddings |
| External AI | Anthropic API, `ddgs` web search |
| Document processing | PyMuPDF, python-docx, ezdxf, IfcOpenShell, Pillow |
| Frontend | Plain HTML and JavaScript, Mermaid served locally |
| Infrastructure | Docker Compose, nginx, socat |

## Key decisions

| Decision | Rejected | Reason |
| --- | --- | --- |
| Every question goes to the local archive first | Ask Claude first | Every question would leave the office |
| SQL Server 2022, vector search in Python | SQL Server 2025 | 2025 crashes under Rosetta on Apple Silicon (AVX) |
| Models run natively on the host | Models in Docker | Access to the Metal GPU |

## Limits

This is a demo: no per-document permissions, test accounts instead of single sign-on, tests cover security rules only.
The data loss prevention does not catch paraphrased content.

## More

- [System design](docs/Design.md): components, flows, data model
- [Technical documentation](docs/Technik.md): installation and design in detail (German)
- [User guide](docs/Anwender.md) (German)

## License

[MIT](LICENSE) for the project's own code. See [third-party components](THIRD_PARTY.md), in particular PyMuPDF (AGPL).
