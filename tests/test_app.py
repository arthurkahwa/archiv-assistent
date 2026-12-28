"""Sicherheitstests der App (ohne Datenbank)."""

import time

from fastapi.testclient import TestClient

from app import ingest, main, store


def test_api_requires_login_even_with_forged_host():
    client = TestClient(main.app)
    for path in ("/api/documents/1", "/api/files/1", "/api/files/1/page/1.png", "/api/audit"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Host": "x/api/health?"}).status_code == 401


def test_html_is_downloaded_not_rendered(tmp_path):
    f = tmp_path / "x.html"
    f.write_text("<script>alert(1)</script>")
    r = main._file_response(f)
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.media_type == "application/octet-stream"


def test_symlinks_are_not_indexed(tmp_path):
    (tmp_path / "archive").mkdir()
    (tmp_path / "secret").write_text("geheim")
    (tmp_path / "archive" / "link.txt").symlink_to(tmp_path / "secret")
    (tmp_path / "archive" / "echt.txt").write_text("ok")
    assert [p.name for p in ingest._walk(tmp_path / "archive")] == ["echt.txt"]


def test_company_pattern():
    assert ingest._RE_FIRMA.search("an Muster Fassadensysteme GmbH").group(1) == "Muster Fassadensysteme GmbH"
    assert ingest._RE_FIRMA.search("Ingenieurbüro Brandschutz Huber KG.").group(1).endswith("Huber KG")
    start = time.monotonic()
    ingest._RE_FIRMA.search("A" * 5000)
    ingest._RE_FIRMA.search("Aa " * 5000)
    assert time.monotonic() - start < 1


def test_project_folder_terms():
    terms = store.project_terms("2104_Wohnanlage_Lindenhof")
    assert "Lindenhof" in terms and "Wohnanlage" not in terms
    assert store.contains_term("Frage zu lindenhof?", "Lindenhof")
