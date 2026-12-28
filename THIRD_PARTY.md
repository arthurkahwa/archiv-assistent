# Fremdkomponenten

Die MIT-Lizenz in `LICENSE` gilt für den eigenen Code dieses Projekts. Fremdkomponenten behalten ihre Lizenzen.

| Komponente | Lizenz | Hinweis |
| --- | --- | --- |
| PyMuPDF | AGPL-3.0 oder kommerziell (Artifex) | Wer die Anwendung weitergibt oder als Dienst anbietet, muss die AGPL erfüllen oder eine kommerzielle Lizenz erwerben. |
| IfcOpenShell | LGPL-3.0-or-later | wird beim Image-Bau per pip installiert |
| ezdxf | MIT | |
| SQL Server 2022 Developer | Microsoft-EULA | nur für Entwicklung und Test, nicht für den Produktivbetrieb |
| Mermaid 11.17.2 (`app/static/mermaid.min.js`) | MIT | Lizenztext unten |

Die weiteren Python-Pakete stehen in `app/requirements.txt` und `gateway/requirements.txt`.

## Mermaid

```text
The MIT License (MIT)

Copyright (c) 2014 - 2022 Knut Sveidqvist

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
