"""v1.1.8 — 메뉴에서 빠져나오기: 닫기 버튼·ESC·바깥 클릭·토글.

신고: "메뉴 설정만 들어오면 나가질 못하는데 메뉴밖으로"
원인: 닫기 ×가 작고(터치 목표 24px 규칙에서 빠짐), 상단 메뉴 모드에서는
바깥쪽을 눌러도 안 닫히고, 같은 메뉴 버튼을 다시 눌러도 토글이 안 됐다.
설정만이 아니라 모든 패널·모달이 같은 기준으로 나가는 길을 갖는지 본다.
"""
from __future__ import annotations

import re

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"
CLOSE_IDS = ("drawer-close", "alarm-close", "upd-close",
             "addsrc-close", "modal-close", "tgwin-close")
PANELS = ("fault", "input", "channels", "history", "rules", "logo", "settings")


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def test_current_version():
    assert VERSION == "1.1.11"
    assert ">v1.1.11</span>" in _html()


# ---------------------------------------------------------- 또렷한 닫기 버튼
def test_close_buttons_are_text_not_tiny_x():
    html = _html()
    for cid in CLOSE_IDS:
        m = re.search(r'<button class="x" id="' + cid + r'"[^>]*>([^<]*)</button>', html)
        assert m, f"{cid} 버튼이 없다"
        assert m.group(1) == "닫기", f"{cid}가 글자 '닫기'가 아니다: {m.group(1)!r}"


def test_close_button_big_and_fixed_right():
    css = _css()
    m = re.search(r"\.x\{([^}]*)\}", css)
    assert m, ".x 규칙이 없다"
    body = m.group(1)
    assert "margin-left:auto" in body          # 머리글 오른쪽 고정
    assert "min-height:36px" in body           # 24px 규칙보다 크게
    assert "font-weight:700" in body
    assert "border:1px solid #5ac8fa" in body  # 눈에 띄는 테두리


def test_drawer_title_shows_current_panel():
    assert 'id="drawer-title"' in _html()
    js = _js()
    for p in PANELS:
        assert re.search(r"\b" + p + r":\s*'", js), f"PANEL_TITLES에 {p}가 없다"
    assert "PANEL_TITLES[p]" in js


# ---------------------------------------------------------- 나가는 길 네 가지
def test_same_menu_button_toggles_closed():
    js = _js()
    assert "if (S.drawer === panel && !d.hidden) { closeDrawer(); return; }" in js


def test_outside_click_closes_in_both_modes():
    js = _js()
    # 오른쪽 모드: scrim 클릭
    assert "safeBind('#scrim', () => closeDrawer());" in js
    # 상단 모드(scrim 없음): 문서 클릭 감지, 드로어 안·여는 버튼은 제외
    assert "document.addEventListener('click'" in js
    assert "e.target.closest('#drawer')" in js
    assert "#menubar [data-panel], #btn-menu-off, #btn-settings, #btn-history, #btn-fault" in js


def test_escape_closes_drawer_and_modals():
    js = _js()
    assert "if (e.key !== 'Escape') return;" in js
    for fn in ("closeModal", "closeDrawer", "closeUpdate", "closeAddSource", "closeTelegram"):
        assert fn in js


def test_modals_close_on_backdrop_click():
    js = _js()
    for mid, fn in (("modal", "closeModal"), ("upd", "closeUpdate"),
                    ("addsrc", "closeAddSource"), ("tgwin", "closeTelegram")):
        assert f"e.target.id === '{mid}'" in js and fn in js, mid


def test_close_then_reopen_not_hidden_by_old_timer():
    """닫자마자 다시 열면 예전 타이머가 새 드로어를 숨기지 않는다."""
    js = _js()
    assert "clearTimeout(drawerCloseTimer)" in js
    # 닫을 때 상태가 즉시 풀려 토글이 바로 동작한다
    assert re.search(r"function closeDrawer\([^)]*\) \{[^}]*S\.drawer = null;", js, re.S)
