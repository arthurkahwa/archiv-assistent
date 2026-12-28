# System design

Back to the [README](../README.md).

## 1. Containers and networks

Only `gateway`, `llm-bridge` and `edge` are on a network with internet access.

```mermaid
flowchart LR
  B[Browser] -->|127.0.0.1:8080| E[edge<br>nginx]
  subgraph lan["lan: internal Docker network"]
    E --> A[app<br>FastAPI]
    A -->|TDS| S[(mssql<br>SQL Server 2022)]
    A -->|HTTP| G[gateway<br>FastAPI]
    A -->|HTTP| L[llm-bridge<br>socat]
  end
  subgraph host["Host machine"]
    M[oMLX model server<br>Metal GPU]
  end
  L -->|one port only| M
  G --> C[Anthropic]
  G --> W[Web search and pages]
```

## 2. Components

```mermaid
flowchart TB
  subgraph app
    main[main<br>API, sessions] --> chat[chat<br>answering]
    main --> admin[admin<br>roles, IT settings]
    main --> ingest[ingest<br>indexing]
    ingest --> extractors[extractors<br>file formats]
    ingest --> store[store<br>SQL, hybrid search]
    chat --> store
    ingest --> llm[llm<br>model client]
    chat --> llm
  end
  subgraph gateway
    api[API] --> dlp[DLP policy]
    api --> audit[audit log]
    api --> out[model and web clients]
  end
  chat -->|question| api
  ingest -->|DLP policy + token| api
```

## 3. Indexing

```mermaid
flowchart LR
  F[Archive folder<br>read only] --> W{Changed?}
  W -->|no| K[Keep]
  W -->|yes| X[Extract text]
  X -->|images| V[Vision model<br>description]
  X --> C[Chunks with project,<br>path and page header]
  V --> C
  C --> E[Embeddings]
  C --> N[Entities]
  E --> D[(Database)]
  N --> D
  D --> P[DLP policy<br>blocklist + fingerprints]
  P --> G[Gateway]
```

## 4. Answering a question

The archive is always asked first. Leaving the office needs a decision.

```mermaid
sequenceDiagram
  actor U as User
  participant A as app
  participant M as Local model
  participant G as gateway
  participant X as Internet
  U->>A: Question
  A->>A: Hybrid search
  A->>M: Question + numbered sources
  M-->>A: Answer with citations
  alt Archive has the answer
    A-->>U: Answer and sources
  else No answer
    A-->>U: Offer external AI or web search
    U->>A: Approve
    A->>G: Question text or search terms
    G->>G: DLP check
    alt Passes
      G->>X: Request
      X-->>G: Result
      G-->>A: Result
      A-->>U: Answer
    else Blocked
      G-->>A: Reason
      A-->>U: Nothing was sent
    end
  end
```

## 5. Data loss prevention

The gateway fails closed: no complete policy means no external request.

```mermaid
flowchart TD
  T[Outgoing text] --> P{Complete policy<br>loaded?}
  P -->|no| B[Block]
  P -->|yes| N[Normalise: Unicode, case,<br>spaces, hyphens, underscores]
  N --> L{Blocklisted term?}
  L -->|yes| B
  L -->|no| F{Eight-word passage<br>from the archive?}
  F -->|yes| B
  F -->|no| S[Send]
  B --> A[(Audit log)]
  S --> A
```

## 6. Who may send what

```mermaid
flowchart TD
  Q[Question without an archive answer] --> T{Team cleared<br>by IT?}
  T -->|no| N[No external AI]
  T -->|yes| S{Automatic switch on<br>and allowed?}
  S -->|no| C[Ask the user to confirm]
  S -->|yes| K{All IT criteria met?}
  K -->|no| C
  K -->|yes| G[Send to gateway]
  C -->|confirmed| G
  G --> D[DLP check]
```

## 7. Data model

```mermaid
erDiagram
  documents ||--o{ chunks : "split into"
  documents ||--o{ doc_entities : mentions
  entities ||--o{ doc_entities : "found in"
  documents {
    int id
    string rel_path
    string kind
    string project
    string status
  }
  chunks {
    int id
    int doc_id
    int page
    string text
    binary embedding
  }
  entities {
    int id
    string type
    string name
  }
  doc_entities {
    int doc_id
    int entity_id
    int count
  }
```
