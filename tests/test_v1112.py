"""v1.1.12 — [프로그램 종료] 버튼 무반응과 전체화면 메뉴바 잔류 수정.

신고: 종료 버튼을 눌러도 동작하지 않고, 전체화면을 눌러도 메뉴바가 그대로 보인다.
원인: 종료 버튼 연결이 설정·상태 조회 뒤 늦은 초기화에만 있었고, 확인을 브라우저
confirm으로 물어 앱 창에서 조용히 취소될 수 있었다. 전체화면은 문서 전체를 키워
상단 바·메뉴바까지 함께 보였다.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from sdi_monitor.config import BASE_DIR, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


def _read(name: str) -> str:
    # 윈도우 체크아웃(CRLF)에서도 같은 검사가 되게 줄바꿈을 통일한다.
    return (STATIC / name).read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def test_version_1112():
    assert VERSION == "1.1.12"
    assert ">v1.1.12</span>" in _read("index.html")


def test_quit_button_bound_in_critical_controls():
    js = _read("app.js")
    critical = js.split("function bindCriticalControls()")[1].split("async function boot()")[0]
    assert "safeBind('#btn-quit'" in critical
    assert "safeBind('#quit-yes'" in critical
    assert "safeBind('#quit-cancel'" in critical
    # 늦은 초기화에서 다시 연결하지 않는다(연결이 시작 조회에 막히던 경로 제거).
    assert "$('#btn-quit').onclick" not in js


def test_quit_uses_in_page_confirm_not_browser_confirm():
    js = _read("app.js")
    html = _read("index.html")
    assert 'id="quit-confirm"' in html
    assert 'id="quit-yes"' in html and 'id="quit-cancel"' in html
    assert "function quitApp()" in js and "async function doQuit()" in js
    assert "/api/shutdown" in js
    quit_part = js.split("function quitApp()")[1].split("function clock()")[0]
    assert "confirm(" not in quit_part
    assert "alert(" not in quit_part
    assert "quit-error" in quit_part  # 실패 이유를 화면에 보여 준다


def test_shutdown_endpoint_still_local_only():
    client = TestClient(create_app(Config()))
    # TestClient는 로컬로 취급되므로 종료 훅 없이도 ok 응답이 와야 한다.
    r = client.post("/api/shutdown")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_fullscreen_hides_chrome_and_has_exit_button():
    css = _read("style.css")
    html = _read("index.html")
    js = _read("app.js")
    assert 'id="btn-fullscreen-exit"' in html
    assert "전체화면 끄기" in html
    for sel in ("body.is-fullscreen .topbar", "body.is-fullscreen .menubar",
                ":fullscreen .topbar", ":fullscreen .menubar",
                ":-webkit-full-screen .menubar"):
        assert sel in css
    assert "body.is-fullscreen .fullscreen-exit{display:inline-flex}" in css
    assert "classList.toggle('is-fullscreen'" in js
    assert "safeBind('#btn-fullscreen-exit'" in js
    # 전체화면 ESC는 브라우저가 맡는다 — 메뉴 닫기와 겹치지 않게 먼저 빠진다.
    assert "document.fullscreenElement || document.webkitFullscreenElement) return;" in js
