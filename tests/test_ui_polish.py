"""UI 다듬기 시험 — ui-ux-pro-max 스킬 규칙을 MCR 웹 UI에 적용한 것.

스킬 규칙(§1 대비·포커스·건너뛰기, §2 터치 목표, §4 이모지 금지,
§5 간격·브레이크포인트, §7 reduced-motion)이 화면에 남아 있는지 본다.
밝고 간결한 스타일·큰 글씨·장애 강조·상단 메뉴 구조는 바꾸지 않는다.
버전은 올리지 않는다.
"""
from __future__ import annotations

import re

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"
EMOJI = ("⚡", "🔄", "💬", "📁", "🔌")


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def test_version_unchanged():
    assert VERSION == "1.1.18"


# ---------------------------------------------------------------- §4 이모지 금지
def test_no_emoji_icons_in_ui():
    for name, text in (("style.css", _css()), ("app.js", _js()), ("index.html", _html())):
        for e in EMOJI:
            assert e not in text, f"{name}에 이모지 아이콘 {e}가 남아 있다"
    # 신호 끊기 상태는 글자로 보인다
    assert ">끊기</button>" in _js() or "끊기" in _js()
    assert "전체 끊기" in _html() and "전체 복구" in _html()
    assert "파일 찾기" in _html() and "텔레그램 창" in _html()


# ---------------------------------------------------------------- §1 대비 4.5:1
def test_low_contrast_grays_are_gone():
    css = _css()
    for bad in ("#67798a", "#6b8090", "#5f7385", "#5f6f7d"):
        assert bad not in css, f"대비 4.5:1 미달 색 {bad}가 남아 있다"
    # 밝힌 대체색이 제자리에 있다 (실측 7.0:1 이상)
    assert "#93a8bc" in css


def test_focus_ring_visible_everywhere():
    css = _css()
    assert "button:focus-visible" in css and "outline:2px solid #5fe0ff" in css
    assert "input:focus-visible" in css and "select:focus-visible" in css


def test_skip_link_and_main_focus_target():
    html = _html()
    assert 'class="skip-link" href="#main"' in html
    assert '<main id="main" tabindex="-1">' in html
    assert ".skip-link:focus{top:12px}" in _css()


def test_toggle_states_announced():
    html = _html()
    js = _js()
    assert 'id="btn-program-mode" aria-pressed="false"' in html
    assert "pm.setAttribute('aria-pressed'" in js
    assert 'aria-pressed="${c.demo_cut' in js
    assert 'aria-live="polite"' in html  # 하단 배너 상태 변화


# ---------------------------------------------------------------- §2 터치 목표 24px
def test_interactive_targets_at_least_24px():
    css = _css()
    for sel in (".btn.small", ".dtab", ".ds-btn", ".ds-chip", ".rchip",
                ".dg-pal-chip", ".cell-demo", ".cell-del"):
        m = re.search(re.escape(sel) + r"\{[^}]*min-height:24px", css)
        assert m, f"{sel}에 min-height:24px이 없다"
    assert "min-height:28px" in css  # .btn


# ---------------------------------------------------------------- §5 간격·브레이크포인트
def test_spacing_rhythm_and_breakpoints():
    css = _css()
    assert re.search(r"\.grid\{\s*flex:1 1 auto;min-height:0;display:grid;gap:8px", css)
    assert ".tools{display:flex;align-items:center;gap:8px" in css
    for bp in ("max-width:375px", "max-width:560px", "max-width:768px",
               "max-width:1024px", "max-width:1440px"):
        assert bp in css, f"브레이크포인트 {bp}가 없다"


# ---------------------------------------------------------------- §7 reduced-motion
def test_reduced_motion_stops_blinking():
    css = _css()
    m = re.search(r"@media \(prefers-reduced-motion:reduce\)\{([^}]*)\}", css, re.S)
    assert m, "reduced-motion 규칙이 없다"
    body = m.group(1)
    for sel in (".live-dot", ".cell.fault", ".cell.fault .badge"):
        assert sel in body, f"reduced-motion에서 {sel} 깜빡임을 멈추지 않는다"
    assert "animation:none" in body
    # 그래도 장애 테두리는 남는다 (색만으로 알리지 않음 + 테두리 유지)
    assert ".cell.fault{border:2px solid #ff4d4f" in css


# ---------------------------------------------------------------- 구조 유지
def test_structure_unchanged():
    html = _html()
    for needle in ('id="menubar"', 'id="alarm-dock"', 'id="layout-select"',
                   'id="grid-main"', 'id="layout-mini"', 'class="banner ok"'):
        assert needle in html, needle
    css = _css()
    assert ".cell.fault" in css and "faultPulse" in css  # 장애 강조 유지
    assert "--bg:#141b23" in css  # 밝은(밝힌) 팔레트 유지 — 다크모드로 되돌리지 않음
