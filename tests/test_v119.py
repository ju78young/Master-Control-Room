"""v1.1.9 — 메뉴가 화면을 다 덮지 않고, 다른 곳을 누르면 닫힌다.

신고: 큰 [닫기] 버튼은 보이지만 다른 메뉴를 건드리면 메뉴가 닫히지 않는다.
원인: 상단 메뉴 모드 드로어가 메뉴바 아래 화면을 전부 덮어 바깥쪽을 누를 곳이
없었고, 일부 버튼은 클릭 전파를 막아 문서 클릭 감지까지 닿지 않았다.
상단 메뉴바 오른쪽 [메뉴 끄기] 버튼도 함께 확인한다.
"""
from __future__ import annotations

import re

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _function_body(js: str, name: str) -> str:
    m = re.search(
        r"(?:async\s+)?function\s+" + re.escape(name) + r"\([^)]*\)\s*\{(.*?)\n\}",
        js,
        re.S,
    )
    assert m, f"{name} 함수가 없다"
    return m.group(1)


def test_version_119():
    assert VERSION == "1.1.11"
    assert ">v1.1.11</span>" in _html()


def test_top_menu_drawer_leaves_outside_area_and_scrolls_inside():
    css = _css()
    assert "height:min(75vh,calc(100dvh - 102px))" in css
    assert "max-height:min(75vh,calc(100dvh - 102px))" in css
    assert "flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden" in css
    # 오른쪽 메뉴 모드는 예전처럼 화면 전체 높이
    assert re.search(
        r"body\.menu-right \.drawer\{top:0;right:0;left:auto;bottom:0;.*?max-height:none;",
        css,
        re.S,
    )


def test_outside_click_uses_capture_phase():
    js = _js()
    m = re.search(
        r"document\.addEventListener\('click', e => \{(.*?)\n  \}, true\);",
        js,
        re.S,
    )
    assert m, "캡처 단계 바깥 클릭 감지가 없다"
    body = m.group(1)
    assert "e.target.closest('#drawer')" in body
    assert "#menubar [data-panel], #btn-menu-off" in body
    assert "closeDrawer();" in body


def test_opening_modal_closes_drawer_first():
    js = _js()
    for name in ("openClip", "openLive", "openAddSource", "openUpdate"):
        assert "closeDrawer()" in _function_body(js, name), name
    # 텔레그램 창은 어두운 막을 이어 쓰므로 막을 남기고 닫는다
    assert "closeDrawer(true);" in _function_body(js, "openTelegram")


def test_menu_off_button_at_right_end_of_menubar():
    html = _html()
    menubar = re.search(r'<div class="menubar" id="menubar".*?</div>', html, re.S)
    assert menubar, "상단 메뉴바가 없다"
    assert menubar.group(0).rstrip().endswith(
        'title="열려 있는 메뉴 화면을 닫습니다">메뉴 끄기</button>\n  </div>'
    )
    assert 'id="btn-menu-off"' in menubar.group(0)
    assert "disabled" in menubar.group(0)


def test_menu_off_button_state_and_click():
    js = _js()
    assert "safeBind('#btn-menu-off', () => closeDrawer());" in js
    body = _function_body(js, "syncMenuOffButton")
    assert "document.body.classList.toggle('drawer-open', open);" in body
    assert "b.disabled = !open;" in body
    assert "b.classList.toggle('on', open);" in body
    # 열 때(패널 전환)와 닫을 때 모두 상태를 맞춘다
    assert "syncMenuOffButton();" in _function_body(js, "switchPanel")
    assert "syncMenuOffButton();" in _function_body(js, "closeDrawer")


def test_menu_off_button_dim_closed_emphasized_open():
    css = _css()
    closed = re.search(r"\.mbtn\.menu-off\{([^}]*)\}", css)
    opened = re.search(r"\.mbtn\.menu-off\.on\{([^}]*)\}", css)
    assert closed and opened
    assert "position:sticky" in closed.group(1)
    assert "right:0" in closed.group(1)
    assert "min-height:32px" in closed.group(1)
    assert "opacity:.65" in closed.group(1)
    assert "background:#9b2c2c" in opened.group(1)
    assert "color:#fff" in opened.group(1)
    assert "opacity:1" in opened.group(1)


def test_menu_off_button_works_in_right_menu_mode():
    css = _css()
    assert "body.menu-right.drawer-open .menubar{display:flex;position:fixed;" in css
    assert "body.menu-right.drawer-open .menubar>*:not(#btn-menu-off){display:none}" in css
    assert "body.menu-right.rules-wide.drawer-open .menubar{right:min(632px,94vw)}" in css


def test_existing_close_paths_still_present():
    js = _js()
    assert "safeBind('#drawer-close', () => closeDrawer());" in js
    assert "if (S.drawer === panel && !d.hidden) { closeDrawer(); return; }" in js
    assert "if (e.key !== 'Escape') return;" in js
    assert "safeRun('메뉴 닫기', () => closeDrawer());" in js
    # 다른 메뉴 버튼은 패널 전환을 유지한다
    assert "safeBind(b, () => openDrawer(b.dataset.panel))" in js
