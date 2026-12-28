# Anleitung für Anwender

## Wozu dient der Archiv-Assistent?

Er beantwortet Fragen aus den Unterlagen Ihres Büros und zeigt, woher jede Aussage stammt.

## Ein Beispiel

Die Bauleitung bekommt eine Mangelmeldung zur Fassade und möchte wissen, was dazu schon dokumentiert ist.
Sie tippt die Frage in das Eingabefeld.
Der Assistent antwortet in kurzen Sätzen, mit Belegen wie [Q1], und weist auf Querverweise hin, etwa denselben Raum in Plan, Foto und Schriftverkehr.

## So arbeiten Sie damit

1. Anmelden.
2. Frage eingeben. Jede Frage wird zuerst im Archiv beantwortet.
3. Antwort anhand der Quellen prüfen. Vorschaubilder zeigen zitierte Fotos und PDF-Seiten.
4. Wenn das Archiv nichts findet, können Sie selbst entscheiden:
   - **AI fragen:** Nur Ihr Fragetext (mit früheren Nachrichten an Claude) geht an das externe Modell.
   - **Websuche:** Sie sehen die vorgeschlagenen Suchbegriffe und bestätigen sie, bevor gesucht wird.

## Was verlässt das Haus?

| Was | Verlässt das Haus? |
| --- | --- |
| Dokumente, Pläne, Fotos | nein |
| Fragen an das Archiv | nein |
| Frage an Claude | ja, nach Ihrem Klick oder über die Automatik |
| Suchbegriffe der Websuche | ja, nach Ihrer Bestätigung |

Das Gateway blockiert Anfragen, die gesperrte Begriffe oder wörtliche Passagen aus dem Archiv enthalten.
**Dieser Schutz ist nicht vollständig:** Umformulierte Inhalte und Namen, die das System nicht kennt, erkennt er nicht.
Schreiben Sie deshalb nichts Vertrauliches in eine Frage, die nach außen gehen soll.

## Die Automatik

Der Schalter „AI automatisch fragen“ ist standardmäßig aus.
Ist er an und von der IT freigegeben, geht eine Frage ohne Rückfrage an Claude, wenn sie alle eingestellten Kriterien erfüllt.

## Was die IT einstellt

Welche Teams Claude und die Automatik nutzen dürfen, welche Modelle zur Wahl stehen und welche Begriffe zusätzlich gesperrt sind.
In der Voreinstellung darf kein Team Claude nutzen.

## Grenzen

- Antworten können falsch oder unvollständig sein. Prüfen Sie die Quellen.
- Es gibt keine Rechte pro Dokument: Wer angemeldet ist, kann jede zitierte Datei öffnen.
- Revit- und ArchiCAD-Dateien sind nur über Dateiangaben auffindbar. Für die Inhaltssuche als IFC exportieren.
