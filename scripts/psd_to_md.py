"""Wandelt die buildingSMART-Property-Set-Definitionen (PSD-XML) in eine Markdown-Datei um.

Aufruf: python3 -I psd_to_md.py <psd-ordner> <ziel.md>
Je Eigenschaftssatz: Name (mit deutschem Namen), Definition, gültige Klassen und alle Eigenschaften
mit deutschem Namen, Datentyp und Definition – damit die Suche auch deutsche Begriffe findet.
"""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def child(el, name):
    return next((c for c in el if local(c.tag) == name), None)


def text(el, name) -> str:
    c = child(el, name)
    return " ".join((c.text or "").split()) if c is not None else ""


def alias(el, list_name: str, lang: str = "de") -> str:
    c = child(el, list_name)
    if c is None:
        return ""
    for a in c:
        if (a.get("lang") or "").lower().startswith(lang):
            return " ".join((a.text or "").split())
    return ""


def data_type(prop) -> str:
    pt = child(prop, "PropertyType")
    if pt is None or not len(pt):
        return ""
    kind = local(pt[0].tag)
    dt = next((d for d in pt[0].iter() if local(d.tag) == "DataType"), None)
    enum = [" ".join((e.text or "").split()) for e in pt[0].iter() if local(e.tag) == "EnumItem"]
    out = f"{kind}" + (f", {dt.get('type')}" if dt is not None and dt.get("type") else "")
    return out + (f", Werte: {', '.join(enum)}" if enum else "")


def convert(src: Path, dst: Path) -> int:
    lines = ["# IFC 4.3 – Eigenschaftssätze (Property Sets) mit Eigenschaften",
             "", "Quelle: buildingSMART IFC4.x-development, reference_schemas/psd (CC BY-ND 4.0, unverändert umgewandelt).", ""]
    n = 0
    for f in sorted(src.glob("*.xml")):
        root = ET.parse(f).getroot()
        name = text(root, "Name")
        de = alias(root, "PsetAliases") or alias(root, "QtoAliases")
        classes = [" ".join((c.text or "").split()) for c in root.iter() if local(c.tag) == "ClassName"]
        lines += [f"## {name}" + (f" ({de})" if de else ""), "", text(root, "Definition"), ""]
        if classes:
            lines += [f"Gilt für: {', '.join(classes)}", ""]
        for p in root.iter():
            if local(p.tag) not in ("PropertyDef", "QtoDef"):
                continue
            pde = alias(p, "NameAliases")
            # Name des Eigenschaftssatzes in jeder Zeile: jeder Suchabschnitt bleibt eindeutig zuordenbar
            lines.append(f"- {name} · **{text(p, 'Name')}**" + (f" ({pde})" if pde else "") +
                         f" – {data_type(p)} – {text(p, 'Definition')}")
        lines.append("")
        n += 1
    dst.write_text("\n".join(lines), encoding="utf-8")
    return n


if __name__ == "__main__":
    print(convert(Path(sys.argv[1]), Path(sys.argv[2])), "Eigenschaftssätze")
