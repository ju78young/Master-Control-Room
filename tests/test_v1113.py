"""v1.1.13 — 창은 뜨는데 안의 버튼이 안 먹던 문제 수정.

원인: v1.1.12에서 추가한 종료 확인 창과 [전체화면 끄기] 버튼이
<script src="/static/app.js"> 뒤에 있었다. 스크립트가 즉시 boot()를 실행해
아직 DOM에 없는 버튼을 safeBind가 조용히 건너뛰었고, 그래서 확인 창은
뜨지만 [종료]/[취소]가, 전체화면은 되지만 [전체화면 끄기]가 안 먹었다.
업데이트 확인은 창을 열자마자 자동 확인이 돌며 버튼이 비활성화돼
눌러도 무반응처럼 보였다.
"""
from __future__ import annotations

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def test_version_1113():
    assert VERSION == "1.1.13"
    assert ">v1.1.13</span>" in _read("index.html")


def test_script_loads_after_all_critical_elements():
    html = _read("index.html")
    script_at = html.index('<script src="/static/app.js"></script>')
    for element_id in (
        "btn-update", "upd-check", "upd-close",
        "btn-quit", "quit-confirm", "quit-yes", "quit-cancel",
        "btn-fullscreen", "btn-fullscreen-exit", "quit-screen",
    ):
        assert html.index(f'id="{element_id}"') < script_at, element_id


def test_boot_waits_for_dom_and_safebind_retries_missing_elements():
    js = _read("app.js")
    assert "document.readyState === 'loading'" in js
    assert "document.addEventListener('DOMContentLoaded', startBoot" in js
    safe_bind = js.split("function safeBind(")[1].split("function safeRun(")[0]
    assert "DOMContentLoaded" in safe_bind
    assert "safeBind(selector, handler, event)" in safe_bind


def test_update_check_button_stays_clickable_while_checking():
    js = _read("app.js")
    check = js.split("async function checkUpdate()")[1].split("function renderUpdateInfo")[0]
    assert "setDisabled('#upd-check', true)" not in check
    assert "이미 최신 버전을 확인하는 중입니다" in check
    assert "setText('#upd-check', '확인 중…')" in check
    assert "setText('#upd-check', '업데이트 확인')" in check


def test_diagram_button_ids_match_html():
    """계통도 버튼 ID가 HTML과 어긋나면 시작 코드가 중단돼 뒤쪽 버튼까지 죽는다."""
    html = _read("index.html")
    js = _read("app.js")
    for element_id in ("dgb-autoconnect", "dgb-template-apply"):
        assert f'id="{element_id}"' in html
        assert f"safeBind('#{element_id}'" in js
    assert "$('#dgb-auto')" not in js
    assert "$('#dgb-template')" not in js


def test_boot_bindings_cannot_kill_each_other():
    """시작 코드의 버튼 연결은 safeBind로 — 하나가 없어도 나머지는 살아야 한다."""
    js = _read("app.js")
    boot = js.split("async function boot()")[1].split("function startBoot()")[0]
    assert ".onclick =" not in boot
    assert ".onchange =" not in boot


def test_fault_clear_and_epg_message_stay_visible():
    js = _read("app.js")
    assert "c.forced = []" in js
    assert "await fetchState();\n    renderFaultPanel();" in js
    assert "await renderLogoPanel();\n      const m2 = $('#epg-msg');" in js


def test_drawer_open_does_not_depend_on_animation_frame():
    js = _read("app.js")
    open_drawer = js.split("function openDrawer(")[1].split("function closeDrawer(")[0]
    assert "requestAnimationFrame(" not in open_drawer
    assert "d.classList.add('open')" in open_drawer
