"""v1.0.7 시험 — 화살표 연결 UX(실선 기본·ESC 취소), 글자 크기 확대, 멀티뷰어 격자 선택.

브라우저에서 실제로 클릭해 보는 시험은 `tools/verify_v107_ui.py`가 하고,
여기서는 화면·스크립트·스타일이 그 동작을 담고 있는지, 버전·배포 이름이 맞는지를 본다.
"""
from __future__ import annotations

import re

from sdi_monitor.config import BASE_DIR, VERSION, MAX_CHANNELS

STATIC = BASE_DIR / "static"


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 문서·배포 이름
def test_release_notes_cover_connect_grid_and_fonts():
    text = (BASE_DIR / "RELEASE_NOTES_v1.0.7.md").read_text(encoding="utf-8")
    for needle in ("+ 화살표 연결", "출발 채널", "실선", "점선", "ESC", "글자",
                   "4×2", "4×3", "4×4", "자동", "+ 소스 추가", "localStorage"):
        assert needle in text, needle


def test_readme_lists_v107_assets():
    """설치 표의 파일 이름은 지금 VERSION을 따라간다(판이 올라가도 시험이 같은 규칙을 본다)."""
    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    for name in (f"SDI_Monitor-Setup-v{VERSION}.exe",
                 f"SDI_Monitor-v{VERSION}-windows-portable.zip",
                 f"SDI_Monitor-v{VERSION}-macos-arm64.dmg"):
        assert name in text, name
    assert f"v{VERSION}" in text


# ---------------------------------------------------------------- 화면 구성
def test_screen_has_connect_button_and_grid_picker():
    html = _html()
    for needle in ('id="dgb-link"', 'id="dgb-cancel"', 'id="dgb-flip"', 'id="dgb-del"',
                   'id="dg-hint"', 'id="layout-pick"', 'id="btn-add-source"', 'id="mv-count"'):
        assert needle in html, needle
    assert "+ 화살표 연결" in html
    assert "+ 소스 추가" in html
    # v1.1.5 — 격자 버튼 대신 레이아웃 템플릿 선택 상자.
    # v1.1.16 — 선택지는 HTML에 박지 않고 서버 목록(/api/settings)으로 채운다(15종).
    assert 'id="layout-select"' in html
    assert 'value="even-2x4"' in html          # 자바스크립트가 없을 때의 기본 한 줄
    js = _js()
    assert "fillLayoutSelect" in js
    assert '<option value="pgm-center">' not in html      # 선택지는 서버 목록으로 채운다
    # 헷갈리던 방송 용어 버튼은 하단 바에서 빠졌다
    assert 'id="dgb-kind"' not in html
    assert "주 MAIN" not in html and "예비 SUB" not in html
    # 새 안내 문구 그대로
    assert "출발 채널 → 도착 채널을 순서대로 클릭하세요" in html


def test_js_connect_defaults_to_solid_and_can_cancel():
    js = _js()
    assert "function dgConnect" in js
    assert "kind: 'main', label: ''" in js          # 새 화살표는 기본 실선
    assert "dgConnect(false" in js                    # 한 개 이으면 연결 모드 종료
    assert "function cancelPick" in js
    assert "e.key === 'Escape' && DG.editing" in js
    assert "DG.connect" in js
    # 실선 ↔ 점선 전환은 내부 kind(main/spare)를 그대로 쓴다
    assert "e.kind = e.kind === 'spare' ? 'main' : 'spare'" in js
    assert "DG.kind" not in js


def test_js_grid_plan_has_templates_and_persists():
    # v1.1.5 — 격자 대신 레이아웃 템플릿. v1.1.16 — 15종(서버 목록)으로 확장.
    js = _js()
    assert "'even-2x4'" in js and "'pgm-center'" in js and "'pgm-preview'" in js
    assert "LAYOUT_DEFS" in js
    assert "localStorage.setItem('sdi.layout'" in js
    assert "localStorage.getItem('sdi.layout')" in js
    # 격자에 안 들어간 채널은 아래 보조 소스 띠로 (v1.1.16 — 타일 사각형 배치)
    assert "slotMap(chs, plan)" in js and "plan.tiles[slot]" in js


def test_grid_supports_up_to_sixteen_channels():
    assert MAX_CHANNELS == 16           # 4×4 = 16칸


# ---------------------------------------------------------------- 글자 크기
def test_css_enlarges_top_menu_status_and_clock():
    css = _css()
    assert ".topbar{\n  height:60px" in css
    assert "font-size:14.5px" in css                     # 보기 탭 이름
    assert ".clock #clock{font-size:18px" in css          # HH:MM:SS
    assert ".clock #today{font-size:11.5px" in css        # 날짜·요일
    assert re.search(r"\.summary\{display:flex;gap:8px;font-size:16px", css)  # v1.1.14 더 크게
    assert re.search(r"\.summary \.s b\{font-family:var\(--mono\);font-size:22px", css)  # v1.1.14 더 크게
    assert ".btn{\n  font-size:13px" in css
    assert ".btn.add-src{" in css and "font-size:13.5px" in css


def test_css_enlarges_diagram_and_tile_text():
    css = _css()
    assert re.search(r"\.node-top\{[^}]*font-size:14px", css)
    assert re.search(r"\.node-bot\{[^}]*font-size:12\.5px", css)
    assert re.search(r"\.node-bot \.node-state\{[^}]*font-size:11\.5px", css)
    assert re.search(r"\.node-err\{[^}]*font-size:13px", css)
    assert re.search(r"\.i-node\{font-size:14px", css)
    assert re.search(r"\.i-sub\{font-size:12\.5px", css)
    assert re.search(r"\.cell-head\{[^}]*font-size:13px", css)
    # 키운 글자가 작은 타일에서 넘치지 않도록 4×3·4×4는 영상이 남는 높이에 맞춰진다
    assert '#grid-main[data-rows="3"] .cv' in css
    assert '#grid-main[data-rows="4"] .i-chips' in css


def test_css_connect_hint_is_visible_over_diagram():
    css = _css()
    assert ".dg-hint{position:absolute" in css
    assert ".diagram.connecting .dg-msg" in css
    assert ".dg-foot .dgb-link" in css


# ---------------------------------------------------------------- 업데이트 안전
# 지난번 다른 프로그램까지 함께 종류되던 문제가 다시 생기지 않게, 업데이트는
# ① 앱 자신의 PID 하나만 기다리고 ② 이름 단위로 프로세스를 죽이지 않으며
# ③ 받은 파일을 %TEMP%가 아닌 데이터 폴더에 둔다.
def test_update_files_go_to_data_folder_not_system_temp(tmp_path):
    from sdi_monitor import updater
    from sdi_monitor.config import STORAGE

    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    try:
        d = updater.download_dir()
    finally:
        STORAGE.set_root(old)
    assert d == tmp_path / "data" / "updates"
    assert "SDI_Monitor-update" not in str(d)


def test_windows_update_only_waits_for_its_own_pid():
    from sdi_monitor import updater

    script = updater.windows_install_script(
        "portable", "", r"D:\SDI_Monitor", r"D:\SDI_Monitor\SDI_Monitor.exe", 77, "1.0.7",
        log_path="C:/log.txt",
        zip_path=r"D:\SDI_Monitor_Data\updates\SDI_Monitor-v1.0.7-windows-portable.zip",
        work_dir=r"D:\SDI_Monitor_Data\updates")
    assert "Get-Process -Id $targetPid" in script          # 자기 PID 하나만 기다린다
    for bad in ("taskkill", "Stop-Process", "killall", "pkill", "-Name ", "/IM "):
        assert bad not in script, bad
    assert "/CLOSEAPPLICATIONS" not in script and "/RESTARTAPPLICATIONS" not in script
    assert "$env:TEMP" not in script                       # %TEMP%에 받거나 풀지 않는다
    assert r"D:\SDI_Monitor_Data\updates" in script


def test_macos_update_only_watches_its_own_pid():
    from sdi_monitor import updater

    script = updater.macos_install_script("/tmp/x.dmg", "/Applications/SDI Monitor.app",
                                          55, "1.0.7", log_path="/tmp/l.log")
    assert 'kill -0 "$OLDPID"' in script
    for bad in ("killall", "pkill", "kill -9"):
        assert bad not in script, bad


def test_installer_does_not_close_other_apps():
    text = (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    assert "CloseApplications=no" in text
    assert "RestartApplications=no" in text


def test_app_code_has_no_broad_process_kill():
    for py in sorted((BASE_DIR / "sdi_monitor").glob("*.py")):
        text = py.read_text(encoding="utf-8")
        for bad in ("taskkill", "killall", "Stop-Process", "pkill"):
            assert bad not in text, (py.name, bad)
