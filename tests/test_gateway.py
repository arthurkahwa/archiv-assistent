"""Sicherheitstests des Gateways (ohne Netz)."""

import pytest
from fastapi.testclient import TestClient

from gateway import main as gw


@pytest.fixture(autouse=True)
def fresh_policy(monkeypatch, tmp_path):
    monkeypatch.setattr(gw, "policy", gw.Policy())
    monkeypatch.setattr(gw, "GATEWAY_TOKEN", "test-token")
    monkeypatch.setattr(gw, "LOG_DIR", tmp_path)
    monkeypatch.setattr(gw, "AUDIT_FILE", tmp_path / "audit.jsonl")
    monkeypatch.setattr(gw, "POLICY_FILE", tmp_path / "policy.json")


def test_blocks_without_policy():
    assert gw.policy.check("harmlos")[0]


def test_blocks_with_incomplete_policy():
    gw.policy.replace([], [], complete=False)
    assert gw.policy.check("harmlos")[0]


@pytest.mark.parametrize("text", [
    "Wohnanlage_Lindenhof", "wohnanlage   LINDENHOF", "Wohnanlage-Lindenhof",
    "Wohnanlage Linden\u00adhof", "Ｗohnanlage Lindenhof",
])
def test_blocks_spelling_variants(text):
    gw.policy.replace(["Wohnanlage Lindenhof"], [])
    assert gw.policy.check(text)[0]
    assert not gw.policy.check("Wie dämmt man ein Dach?")[0]


@pytest.mark.parametrize("path", ["/policy", "/audit"])
def test_internal_endpoints_need_token(path):
    client = TestClient(gw.app)
    call = client.post if path == "/policy" else client.get
    kwargs = {"json": {}} if path == "/policy" else {}
    assert call(path, **kwargs).status_code == 401
    assert call(path, headers={"X-Gateway-Token": "test-token"}, **kwargs).status_code == 200


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://10.0.0.5/", "http://169.254.169.254/", "http://[::1]/",
    "http://localhost/", "file:///etc/passwd", "http://example.com:9000/",
])
def test_no_requests_into_internal_networks(url):
    with pytest.raises(ValueError):
        gw.fetch_page_text(url)


def test_cli_prompt_cannot_reference_files():
    out = gw.cli_safe("/cost @/logs/policy.json")
    assert "@" not in out and not out.startswith("/")
