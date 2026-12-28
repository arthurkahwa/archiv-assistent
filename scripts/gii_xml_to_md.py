"""Wandelt XML-Gesetzestexte von gesetze-im-internet.de (gii-norm) in Markdown um.

Aufruf: python3 -I gii_xml_to_md.py <xml-datei> <ziel.md>
Jede Norm (§/Artikel) wird eine Überschrift, damit die Suche Paragraphen als Quelle nennen kann.
"""

import sys
import xml.etree.ElementTree as ET


def text_of(el) -> str:
    """Gesamten Text eines Elements, Absätze durch Leerzeilen getrennt."""
    if el is None:
        return ""
    parts = []
    for p in el.iter():
        if p.tag in ("P", "DT", "DD", "LA", "title", "Title"):
            t = " ".join("".join(p.itertext()).split())
            if t:
                parts.append(t)
    if not parts:
        t = " ".join("".join(el.itertext()).split())
        return t
    # Doppelte Texte (verschachtelte Elemente) entfernen, Reihenfolge behalten
    seen, out = set(), []
    for t in parts:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return "\n\n".join(out)


def convert(src: str, dst: str) -> None:
    root = ET.parse(src).getroot()
    lines = []
    for norm in root.findall("norm"):
        meta = norm.find("metadaten")
        abk = meta.findtext("jurabk", "") if meta is not None else ""
        if not lines:
            langue = meta.findtext("langue", "") if meta is not None else ""
            lines += [f"# {abk} – {langue}".strip(" –"), "", "Quelle: gesetze-im-internet.de (amtlicher Text, gemeinfrei nach § 5 UrhG)", ""]
            continue
        gl = meta.find("gliederungseinheit") if meta is not None else None
        if gl is not None:
            bez, tit = gl.findtext("gliederungsbez", ""), gl.findtext("gliederungstitel", "")
            lines += [f"## {bez} {tit}".strip(), ""]
        enbez = meta.findtext("enbez", "") if meta is not None else ""
        titel = meta.findtext("titel", "") if meta is not None else ""
        body = text_of(norm.find("textdaten/text/Content"))
        if enbez or titel:
            lines += [f"### {abk} {enbez} {titel}".strip(), ""]
        if body:
            lines += [body, ""]
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
