"""v1.2.1 시험 — Tailscale 외부 접속 QR 자동 표시.

  · Tailscale이 켜져 있으면(100.64.0.0/10 주소) 설정 화면 QR 영역에
    고정 주소(http://100.x.x.x:8080) QR이 사내망 QR 옆에 함께 뜬다.
  · 꺼져 있으면 QR 대신 "Tailscale 꺼짐" 안내만 뜬다.
  · 감지는 `tailscale ip -4` → 인터페이스 주소 순, Windows/macOS 공통.
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import netutil, server as srvmod
from sdi_monitor.config import BASE_DIR, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
README = (BASE_DIR / "README.md").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def client():
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    with TestClient(app) as c:
        time.sleep(1.0)
        yield c


def test_version_bumped():
    assert VERSION == "1.2.1"


def test_release_notes_exist():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.2.1.md").read_text(encoding="utf-8")
    for token in ("Tailscale", "100.", "QR", "자동 업데이트"):
        assert token in notes, f"{token} 빠짐"


def test_readme_mentions_tailscale():
    assert "Tailscale" in README and "1.2.1" in README


# ------------------------------------------------------------------ 주소 판별
@pytest.mark.parametrize("ip,ok", [
    ("100.64.0.1", True), ("100.101.102.103", True), ("100.127.255.254", True),
    ("100.63.0.1", False), ("100.128.0.1", False),
    ("192.168.1.50", False), ("10.0.0.5", False), ("127.0.0.1", False),
    ("", False), ("abc", False),
])
def test_is_tailscale_ip(ip, ok):
    assert netutil.is_tailscale_ip(ip) is ok


def test_tailscale_ip_prefers_cli(monkeypatch):
    monkeypatch.setattr(netutil, "_from_cli", lambda: "100.99.88.77")
    monkeypatch.setattr(netutil, "_from_interfaces",
                        lambda: (_ for _ in ()).throw(AssertionError("CLI가 있으면 안 봄")))
    assert netutil.tailscale_ip(force=True) == "100.99.88.77"
    assert netutil.tailscale_url(8080) == "http://100.99.88.77:8080"


def test_tailscale_ip_falls_back_to_interfaces(monkeypatch):
    monkeypatch.setattr(netutil, "_from_cli", lambda: None)
    monkeypatch.setattr(netutil, "_from_interfaces", lambda: "100.70.1.2")
    assert netutil.tailscale_ip(force=True) == "100.70.1.2"


def test_tailscale_ip_none_when_off(monkeypatch):
    monkeypatch.setattr(netutil, "_from_cli", lambda: None)
    monkeypatch.setattr(netutil, "_from_interfaces", lambda: None)
    assert netutil.tailscale_ip(force=True) is None
    assert netutil.tailscale_url(8080) is None


def test_tailscale_ip_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(netutil, "_from_cli",
                        lambda: calls.append(1) or "100.70.1.2")
    netutil.tailscale_ip(force=True)
    netutil.tailscale_ip()
    netutil.tailscale_ip()
    assert len(calls) == 1   # 10초 캐시 — 설정 화면 열 때마다 명령을 부르지 않는다


# ------------------------------------------------------------------ API
def test_qr_info_includes_tailscale_on(client, monkeypatch):
    monkeypatch.setattr(srvmod, "tailscale_ip", lambda: "100.99.88.77")
    monkeypatch.setattr(srvmod, "tailscale_url",
                        lambda port: f"http://100.99.88.77:{port}")
    j = client.get("/api/qr").json()
    assert j["url"] and j["png"] == "/qr.png"          # 기존 사내망 QR 유지
    ts = j["tailscale"]
    assert ts["on"] is True and ts["ip"] == "100.99.88.77"
    assert ts["url"].startswith("http://100.99.88.77:")
    assert ts["png"] == "/api/tailscale/qr"


def test_qr_info_tailscale_off(client, monkeypatch):
    monkeypatch.setattr(srvmod, "tailscale_ip", lambda: None)
    monkeypatch.setattr(srvmod, "tailscale_url", lambda port: None)
    ts = client.get("/api/qr").json()["tailscale"]
    assert ts["on"] is False and ts["url"] == ""


def test_tailscale_qr_png_when_on(client, monkeypatch):
    monkeypatch.setattr(srvmod, "tailscale_url",
                        lambda port: f"http://100.99.88.77:{port}")
    r = client.get("/api/tailscale/qr")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_tailscale_qr_404_when_off(client, monkeypatch):
    monkeypatch.setattr(srvmod, "tailscale_url", lambda port: None)
    assert client.get("/api/tailscale/qr").status_code == 404


# ------------------------------------------------------------------ 화면
def test_settings_ui_has_tailscale_qr_box():
    assert 'id="ts-qrbox"' in APP_JS
    assert 'id="tsqr-img"' in APP_JS
    assert "/api/tailscale/qr" in APP_JS
    assert "Tailscale 꺼짐" in APP_JS
    # 기존 사내망·텔레그램 QR은 그대로
    assert 'id="qr-img"' in APP_JS and 'id="botqr-img"' in APP_JS
