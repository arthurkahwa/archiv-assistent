"""Fasst viele kleine Markdown-Dateien (z. B. IFC-4.3-Dokumentation, BCF) zu wenigen Dateien zusammen,
damit die Suche sie als zusammenhängende Dokumente indexiert statt als Tausende Einzeldateien.

Aufruf: python3 -I merge_md.py <ziel.md> <titel> <quellordner> [<quellordner> …]
Jede Quelldatei wird ein Abschnitt "## <relativer Pfad ohne .md>". Inhalt unverändert (interne Nutzung).
"""

import sys
from pathlib import Path


def merge(target: Path, title: str, sources: list[Path]) -> int:
    parts = [f"# {title}", "", "Zusammengeführt aus der offiziellen Dokumentation (unverändert, nur interne Nutzung).", ""]
    count = 0
    for src in sources:
        files = [src] if src.is_file() else sorted(src.rglob("*.md"))
        for f in files:
            text = f.read_text(encoding="utf-8", errors="replace").strip()
            if not text:
                continue
            name = f.relative_to(src.parent).with_suffix("").as_posix()
            parts += [f"## {name}", "", text, ""]
            count += 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(parts), encoding="utf-8")
    return count


if __name__ == "__main__":
    n = merge(Path(sys.argv[1]), sys.argv[2], [Path(p) for p in sys.argv[3:]])
    print(f"{sys.argv[1]}: {n} Dateien")
