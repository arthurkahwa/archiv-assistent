"""Textextraktion aus Archivdateien (PDF, Word, DXF/DWG, IFC, Bilder, Text, E-Mail)."""

import email
import email.policy
import io
import logging
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

log = logging.getLogger(__name__)

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".webp"}
TEXT_EXT = {".txt", ".md", ".csv"}
NATIVE_BIM = {".rvt", ".pln", ".pla"}
MAX_PDF_IMAGES = 10
IFC_CAP = 20000


def _result(kind, title, status="ok", note="", chunks=None, images=None) -> dict:
    return {"kind": kind, "title": title, "status": status, "note": note,
            "chunks": chunks or [], "images": images or []}


def extract(path: Path) -> dict:
    """Extrahiert Text und auszuwertende Bilder aus einer Datei. Fehler führen zu Status 'fehler'."""
    path = Path(path)
    ext = path.suffix.lower()
    kind = ext.lstrip(".") or "unbekannt"
    try:
        if ext == ".pdf":
            return _pdf(path)
        if ext == ".docx":
            return _docx(path)
        if ext == ".doc":
            return _result("doc", path.stem, "nur_metadaten", "Altes Word-Format (.doc) – bitte als DOCX speichern")
        if ext == ".dxf":
            return _dxf(path, path.stem)
        if ext == ".dwg":
            return _dwg(path)
        if ext == ".ifc":
            return _ifc(path)
        if ext in NATIVE_BIM:
            return _result(kind, path.stem, "nur_metadaten", "Natives BIM-Format – für die Suche als IFC exportieren")
        if ext in IMAGE_EXT:
            return _image(path)
        if ext in TEXT_EXT:
            return _text(path)
        if ext == ".eml":
            return _eml(path)
        return _result(kind, path.stem, "nur_metadaten", "Format nicht unterstützt")
    except Exception as exc:
        log.exception("Extraktion fehlgeschlagen: %s", path)
        return _result(kind, path.stem, "fehler", f"Extraktion fehlgeschlagen: {exc}")


# --- PDF ----------------------------------------------------------------------------------

def _pdf(path: Path) -> dict:
    import fitz
    chunks, images = [], []
    with fitz.open(path) as doc:
        title = ((doc.metadata or {}).get("title") or "").strip() or path.stem
        for i, page in enumerate(doc, start=1):
            text = page.get_text("text").strip()
            if text:
                chunks.append({"text": text, "page": i})
            if len(text) < 80 and len(images) < MAX_PDF_IMAGES:
                pix = page.get_pixmap(dpi=150)
                images.append({"bytes": pix.tobytes("png"), "mime": "image/png", "page": i})
        n = doc.page_count
    note = f"{n} Seiten" + (f", {len(images)} Seiten als Bild zur Auswertung" if images else "")
    return _result("pdf", title, chunks=chunks, images=images, note=note)


# --- Word ---------------------------------------------------------------------------------

def _docx(path: Path) -> dict:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(str(path))
    title = (d.core_properties.title or "").strip() or path.stem
    sections: list[list[str]] = [[]]
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, d)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            if style.lower().startswith(("heading", "überschrift", "title", "titel")) and sections[-1]:
                sections.append([])
            sections[-1].append(text)
        elif tag == "tbl":
            for row in Table(el, d).rows:
                cells, prev = [], None
                for c in row.cells:  # verbundene Zellen nur einmal
                    if c._tc is not prev:
                        cells.append(c.text.strip())
                    prev = c._tc
                line = " | ".join(cells)
                if line.strip(" |"):
                    sections[-1].append(line)
    chunks = [{"text": "\n".join(s), "page": None} for s in sections if s]
    return _result("docx", title, chunks=chunks)


# --- DXF / DWG ----------------------------------------------------------------------------

def _dxf(path: Path, name: str, kind: str = "dxf") -> dict:
    import ezdxf
    from ezdxf import recover
    try:
        doc = ezdxf.readfile(str(path))
    except ezdxf.DXFStructureError:
        doc, _ = recover.readfile(str(path))
    texts, attribs, dims = [], [], []
    for layout in doc.layouts:
        for e in layout:
            t = e.dxftype()
            try:
                if t == "TEXT":
                    texts.append(e.dxf.text)
                elif t == "MTEXT":
                    texts.append(e.plain_text())
                elif t == "INSERT":
                    for a in e.attribs:
                        if a.dxf.text:
                            attribs.append(f"{a.dxf.tag}={a.dxf.text}")
                elif t == "DIMENSION":
                    txt = e.dxf.get("text", "")
                    if txt and txt != "<>":
                        dims.append(txt)
            except Exception:
                continue
    uniq = lambda xs: list(dict.fromkeys(x.strip() for x in xs if x and x.strip()))
    parts = [f"Zeichnung {name}",
             "Layouts: " + ", ".join(l.name for l in doc.layouts),
             "Layer: " + ", ".join(sorted(l.dxf.name for l in doc.layers))]
    if attribs:
        parts.append("Attribute: " + "; ".join(uniq(attribs)))
    if dims:
        parts.append("Bemaßungstexte: " + "; ".join(uniq(dims)))
    if texts:
        parts.append("Texte:\n" + "\n".join(uniq(texts)))
    return _result(kind, name, chunks=[{"text": "\n".join(parts), "page": None}])


def _dwg(path: Path) -> dict:
    if not shutil.which("dwg2dxf"):
        return _result("dwg", path.stem, "nur_metadaten",
                       "DWG nicht konvertiert – bitte mit ODA File Converter als DXF ablegen")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / (path.stem + ".dxf")
        subprocess.run(["dwg2dxf", "-y", "-o", str(out), str(path)], capture_output=True, timeout=300)
        if not out.exists():
            return _result("dwg", path.stem, "nur_metadaten",
                           "DWG nicht konvertiert – bitte mit ODA File Converter als DXF ablegen")
        res = _dxf(out, path.stem, kind="dwg")
        res["note"] = "aus DWG konvertiert (LibreDWG)"
        return res


# --- IFC ----------------------------------------------------------------------------------

def _ifc(path: Path) -> dict:
    try:
        import ifcopenshell
        import ifcopenshell.util.element as ifc_el
    except ImportError:
        return _result("ifc", path.stem, "nur_metadaten", "ifcopenshell nicht installiert – IFC nur als Metadaten erfasst")
    m = ifcopenshell.open(str(path))
    projects = m.by_type("IfcProject")
    title = (projects[0].Name if projects and projects[0].Name else path.stem)
    lines = [f"IFC-Modell {path.name}", f"Projekt: {title}", f"Schema: {m.schema}"]
    storeys = [s.Name for s in m.by_type("IfcBuildingStorey") if s.Name]
    if storeys:
        lines.append("Geschosse: " + ", ".join(storeys))
    spaces = [" ".join(x for x in (s.Name, s.LongName) if x) for s in m.by_type("IfcSpace")]
    if spaces:
        lines.append("Räume: " + "; ".join(x for x in spaces if x))
    counts = Counter(e.is_a() for e in m.by_type("IfcElement"))
    if counts:
        lines.append("Bauteile: " + ", ".join(f"{k} {v}" for k, v in counts.most_common()))
    mats = sorted({x.Name for x in m.by_type("IfcMaterial") if x.Name})
    if mats:
        lines.append("Materialien: " + ", ".join(mats))
    for typ in ("IfcWall", "IfcDoor", "IfcWindow"):
        for e in m.by_type(typ)[:15]:
            try:
                psets = ifc_el.get_psets(e)
            except Exception:
                continue
            vals = [f"{k}={v}" for ps in psets.values() for k, v in ps.items()
                    if k != "id" and v not in (None, "") and not isinstance(v, (dict, list))][:12]
            if vals:
                lines.append(f"{typ} {e.Name or e.GlobalId}: " + "; ".join(vals))
            if sum(len(l) for l in lines) > IFC_CAP:
                break
    text = "\n".join(lines)[:IFC_CAP]
    return _result("ifc", title, chunks=[{"text": text, "page": None}])


# --- Bilder -------------------------------------------------------------------------------

def _gps(gps: dict) -> str | None:
    def conv(v, ref):
        d, mnt, s = (float(x) for x in v)
        val = d + mnt / 60 + s / 3600
        return -val if ref in ("S", "W") else val
    try:
        return f"{conv(gps[2], gps.get(1)):.6f}, {conv(gps[4], gps.get(3)):.6f}"
    except Exception:
        return None


def _image(path: Path) -> dict:
    from PIL import Image
    kind = path.suffix.lower().lstrip(".")
    kind = "jpg" if kind == "jpeg" else kind
    data = path.read_bytes()
    info, note = [f"Foto/Bild {path.name}"], ""
    try:
        if kind == "heic":
            try:
                from pillow_heif import register_heif_opener
                register_heif_opener()
            except ImportError:
                pass
        with Image.open(io.BytesIO(data)) as img:
            info.append(f"Größe: {img.width} × {img.height} px")
            exif = img.getexif()
            sub = exif.get_ifd(0x8769) if exif else {}
            date = sub.get(36867) or exif.get(306)
            if date:
                info.append(f"Aufnahmedatum: {date}")
            cam = " ".join(str(x).strip() for x in (exif.get(271), exif.get(272)) if x)
            if cam:
                info.append(f"Kamera: {cam}")
            gps = _gps(exif.get_ifd(0x8825)) if exif and 0x8825 in exif else None
            if gps:
                info.append(f"GPS: {gps}")
            mime = Image.MIME.get(img.format or "", "image/jpeg")
    except Exception as exc:
        note = f"Bild nicht lesbar ({type(exc).__name__}) – nur Metadaten"
        return _result(kind, path.stem, "nur_metadaten", note, chunks=[{"text": "\n".join(info), "page": None}])
    return _result(kind, path.stem, note=note, chunks=[{"text": "\n".join(info), "page": None}],
                   images=[{"bytes": data, "mime": mime, "page": None}])


# --- Text / E-Mail ------------------------------------------------------------------------

def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _text(path: Path) -> dict:
    text = _read_text(path).strip()
    return _result(path.suffix.lower().lstrip("."), path.stem,
                   chunks=[{"text": text, "page": None}] if text else [],
                   note="" if text else "leere Datei")


def _eml(path: Path) -> dict:
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    subject = str(msg.get("subject", "") or "").strip()
    head = [f"Betreff: {subject}", f"Von: {msg.get('from', '')}", f"An: {msg.get('to', '')}"]
    if msg.get("cc"):
        head.append(f"Cc: {msg.get('cc')}")
    head.append(f"Datum: {msg.get('date', '')}")
    body = ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        body = part.get_content()
        if part.get_content_type() == "text/html":
            import re
            body = re.sub(r"<[^>]+>", " ", body)
    attachments = [a.get_filename() for a in msg.iter_attachments() if a.get_filename()]
    if attachments:
        head.append("Anhänge: " + ", ".join(attachments))
    return _result("eml", subject or path.stem, chunks=[{"text": "\n".join(head) + "\n\n" + body.strip(), "page": None}])
