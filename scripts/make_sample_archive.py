"""Erzeugt ein kleines, frei erfundenes Demo-Archiv mit Querbezügen zwischen den Dokumenten.

Aufruf (im App-Container, damit alle Bibliotheken vorhanden sind):
    docker compose run --rm --no-deps -v "$PWD/archive:/out" -v "$PWD/scripts:/scripts:ro" \
        app python /scripts/make_sample_archive.py /out

Alle Namen, Adressen und Firmen sind erfunden.
"""

import sys
from pathlib import Path

import ezdxf
import fitz  # PyMuPDF
from docx import Document
from PIL import Image, ImageDraw

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "archive")


def pdf(path: Path, title: str, pages: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(50, 50, 545, 800), text, fontsize=10.5)
    doc.set_metadata({"title": title})
    doc.save(path)


def docx(path: Path, heading: str, paragraphs: list[str], table: list[list[str]] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    d = Document()
    d.add_heading(heading, level=1)
    for p in paragraphs:
        d.add_paragraph(p)
    if table:
        t = d.add_table(rows=0, cols=len(table[0]))
        for row in table:
            cells = t.add_row().cells
            for i, v in enumerate(row):
                cells[i].text = v
    d.save(path)


def dxf(path: Path, drawing_no: str, title: str, rooms: list[tuple[str, str, float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    d = ezdxf.new()
    msp = d.modelspace()
    d.layers.add("A_RAUM")
    d.layers.add("A_PLANKOPF")
    x = 0
    for nr, name, area in rooms:
        msp.add_lwpolyline([(x, 0), (x + 500, 0), (x + 500, 400), (x, 400)], close=True, dxfattribs={"layer": "A_RAUM"})
        msp.add_text(f"Raum {nr}", dxfattribs={"layer": "A_RAUM", "height": 20}).set_placement((x + 20, 350))
        msp.add_mtext(f"{name}\\P{area:.2f} m²", dxfattribs={"layer": "A_RAUM", "char_height": 15}).set_location((x + 20, 300))
        x += 520
    msp.add_text(f"Plan-Nr. {drawing_no}  Index c", dxfattribs={"layer": "A_PLANKOPF", "height": 25}).set_placement((0, -80))
    msp.add_text(title, dxfattribs={"layer": "A_PLANKOPF", "height": 25}).set_placement((0, -120))
    d.saveas(path)


def photo(path: Path, caption: str, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (1200, 800), color)
    draw = ImageDraw.Draw(img)
    for i in range(0, 1200, 60):
        draw.line([(i, 0), (i - 300, 800)], fill=(200, 200, 200), width=3)
    draw.rectangle([380, 300, 820, 500], outline=(120, 40, 40), width=8)
    draw.text((400, 520), caption, fill=(20, 20, 20))
    img.save(path, "JPEG", quality=88)


def main() -> None:
    p1 = OUT / "2104_Wohnanlage_Lindenhof"
    p2 = OUT / "2207_Kita_Sonnenwiese"

    pdf(p1 / "01_Baubeschreibung" / "Baubeschreibung_Lindenhof.pdf", "Baubeschreibung Wohnanlage Lindenhof", [
        "Projekt 2104 Wohnanlage Lindenhof, Lindenstraße 12, 82140 Olching (fiktiv)\n"
        "Bauherr: Lindenhof Projektentwicklung GmbH\n\n"
        "Fassade: Vorgehängte hinterlüftete Fassade mit Faserzementplatten Typ FZ-Line 12 mm, "
        "Hersteller Muster Fassadensysteme GmbH, Baustoffklasse A2-s1,d0 nach DIN EN 13501-1.\n"
        "Wärmedämmung: Mineralwolle WLG 035, 200 mm, Anforderungen nach GEG.\n"
        "Fenster: Holz-Aluminium, Uw = 0,85 W/(m²K).",
        "Treppenhaus: notwendiger Treppenraum, Wände in F90-A.\n"
        "Raum 2.14 (Technik 2. OG): Lüftungszentrale, Brandschutzklappen K90.\n"
        "Planbezug: Grundriss 2. OG, Plan-Nr. 2104-A-201 Index c.",
    ])
    pdf(p1 / "03_Brandschutz" / "Brandschutzkonzept_Lindenhof.pdf", "Brandschutzkonzept Lindenhof", [
        "Brandschutzkonzept Projekt 2104 Lindenhof, Gebäudeklasse 4.\n"
        "Außenwandbekleidung: schwerentflammbar gefordert; gewählt Faserzementplatten FZ-Line (A2-s1,d0).\n"
        "Raum 2.14: abgetrennt in F90, Türen T30-RS.\n"
        "Aufgestellt: Ingenieurbüro Brandschutz Huber KG, 14.03.2023.",
    ])
    docx(p1 / "05_Schriftverkehr" / "2024-05-06_Mangelanzeige_Fassade.docx", "Mängelanzeige Fassade", [
        "Projekt 2104 Wohnanlage Lindenhof – Mängelanzeige an Muster Fassadensysteme GmbH",
        "An der Nordfassade (Achse 4–6, 2. OG, vor Raum 2.14) haben sich mehrere Faserzementplatten FZ-Line gelöst. "
        "Die Befestigung entspricht nicht Plan 2104-A-201 Index c. Siehe Fotos vom 03.05.2024.",
        "Wir fordern die Mängelbeseitigung bis 31.05.2024 gemäß VOB/B § 13.",
    ], table=[["Pos.", "Bauteil", "Mangel"], ["1", "Fassadenplatte FZ-Line", "Platte gelöst"], ["2", "Unterkonstruktion", "Schraubabstand zu groß"]])
    dxf(p1 / "02_Plaene" / "2104-A-201_Grundriss_2OG.dxf", "2104-A-201", "Grundriss 2. Obergeschoss",
        [("2.12", "Wohnen", 28.4), ("2.13", "Schlafen", 14.2), ("2.14", "Technik", 9.6)])
    photo(p1 / "06_Fotos" / "2024-05-03_Nordfassade_Raum_2.14.jpg", "Nordfassade, Platte geloest (Raum 2.14)", (205, 195, 180))

    pdf(p2 / "01_Baubeschreibung" / "Baubeschreibung_Kita_Sonnenwiese.pdf", "Baubeschreibung Kita Sonnenwiese", [
        "Projekt 2207 Kita Sonnenwiese, Wiesenweg 3, 82140 Olching (fiktiv)\n"
        "Bauherr: Gemeinde Musterstadt\n\n"
        "Fassade: Faserzementplatten FZ-Line 12 mm, Muster Fassadensysteme GmbH, A2-s1,d0 nach DIN EN 13501-1.\n"
        "Gruppenräume mit Akustikdecken; Schallschutz nach DIN 4109.",
    ])
    docx(p2 / "05_Schriftverkehr" / "2025-02-11_Protokoll_Baubesprechung.docx", "Protokoll Baubesprechung 7", [
        "Projekt 2207 Kita Sonnenwiese – Baubesprechung am 11.02.2025",
        "TOP 3 Fassade: Nach den Erfahrungen im Projekt 2104 Lindenhof wird der Schraubabstand der "
        "Unterkonstruktion für FZ-Line-Platten auf 400 mm reduziert. Muster Fassadensysteme GmbH bestätigt.",
        "TOP 4 Brandschutz: Ingenieurbüro Brandschutz Huber KG prüft die Fluchtwege bis 28.02.2025.",
    ])
    print(f"Demo-Archiv erzeugt in {OUT}")


if __name__ == "__main__":
    main()
