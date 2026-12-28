# Archiv-Assistent

[English](README.md) · **Deutsch**

Lokale KI-Recherche im Archiv eines Architekturbüros – mit Quellenangaben, ohne dass Archivinhalte das Haus verlassen.

> **Demo-MVP.** Ein Portfolio-Projekt mit frei erfundenen Beispieldaten, kein Produkt für den Echtbetrieb.

## Das Problem

Wissen liegt in Baubeschreibungen, Protokollen, Plänen, IFC-Modellen und Fotos, verteilt über viele Projektordner.
Cloud-Assistenten könnten suchen helfen, aber die Unterlagen sind vertraulich.

## Die Lösung

- Fragen in normaler Sprache, Antworten mit Belegen aus dem eigenen Archiv.
- Die Sprachmodelle laufen auf dem eigenen Rechner.
- Die Anwendung selbst hat keinen Internetzugang. Nur ein Gateway darf nach außen und prüft jede Anfrage.
- Externe KI (Claude) und Websuche gibt es nur nach Freigabe.

## Auf einen Blick

```mermaid
flowchart LR
  U[Mitarbeitende] --> A
  subgraph haus["Im Büro – Archiv bleibt hier"]
    A[Archiv-Assistent] --> D[(Dokumente, Pläne, Fotos)]
    A --> M[Lokales Sprachmodell]
    A --> G[DLP-Gateway]
  end
  G -- nur nach Freigabe, geprüft --> X[Claude · Websuche]
```

## Zum Weiterlesen

[Systementwurf mit Diagrammen](docs/Design.md) (Englisch)

| Sie möchten … | Dokument |
| --- | --- |
| wissen, was die Anwendung kann und was mit Ihren Daten passiert | [Anleitung für Anwender](docs/Anwender.md) |
| Architektur, Installation und Entscheidungen verstehen | [Technische Dokumentation](docs/Technik.md) |

## Technik in Kürze

Python (FastAPI) · SQL Server 2022 · hybride Suche (Vektor + BM25) · lokale Modelle über eine OpenAI-kompatible Schnittstelle · Docker Compose mit getrennten Netzen · DLP-Gateway

## Lizenz

[MIT](LICENSE) für den eigenen Code. Bitte [Fremdkomponenten](THIRD_PARTY.md) beachten, insbesondere PyMuPDF (AGPL).
