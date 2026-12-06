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


# ---------------------------------------------------------------- 버전·문서
def test_version_is_1_0_7():
    assert VERSION == "1.0.7"
    assert 'VERSION = "1.0.7"' in (BASE_DIR / "sdi_monitor" / "config.py").read_text(encoding="utf-8")
    assert '"1.0.7"' in (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    info = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8-sig")
    assert "filevers=(1, 0, 7, 0)" in info and "'FileVersion', '1.0.7'" in info
    assert (BASE_DIR / "RELEASE_NOTES_v1.0.7.md").exists()


def test_release_notes_cover_connect_grid_and_fonts():
    text = (BASE_DIR / "RELEASE_NOTES_v1.0.7.md").read_text(encoding="utf-8")
    for needle in ("+ 화살표 연결", "출발 채널", "실선", "점선", "ESC", "글자",
                   "4×2", "4×3", "4×4", "자동", "+ 소스 추가", "localStorage"):
        assert needle in text, needle


def test_readme_lists_v107_assets():
    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    for name in ("SDI_Monitor-Setup-v1.0.7.exe",
                 "SDI_Monitor-v1.0.7-windows-portable.zip",
                 "SDI_Monitor-v1.0.7-macos-arm64.dmg"):
        assert name in text, name
    assert "v1.0.7" in text


# ---------------------------------------------------------------- 화면 구성
def test_screen_has_connect_button_and_grid_picker():
    html = _html()
    for needle in ('id="dgb-link"', 'id="dgb-cancel"', 'id="dgb-flip"', 'id="dgb-del"',
                   'id="dg-hint"', 'id="grid-pick"', 'id="btn-add-source"', 'id="mv-count"'):
        assert needle in html, needle
    assert "+ 화살표 연결" in html
    assert "+ 소스 추가" in html
    for mode in ("4x2", "4x3", "4x4", "auto"):
        assert f'data-grid="{mode}"' in html, mode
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


def test_js_grid_plan_has_four_modes_and_persists():
    js = _js()
    assert "GRID_MODES = ['4x2', '4x3', '4x4', 'auto']" in js
    assert "count <= 8 ? 2 : count <= 12 ? 3 : 4" in js      # 자동 규칙
    assert "count <= 12 ? 3 : 4" in js                       # 4×3에 13채널이면 4행
    assert "localStorage.setItem('sdi.grid'" in js
    assert "localStorage.getItem('sdi.grid')" in js
    # 4×3·4×4에서는 보조 소스도 정식 타일로 (띠가 아니라 그리드로)
    assert "const toStrip = extra && plan.strip;" in js


def test_grid_supports_up_to_sixteen_channels():
    assert MAX_CHANNELS == 16           # 4×4 = 16칸


# ---------------------------------------------------------------- 글자 크기
def test_css_enlarges_top_menu_status_and_clock():
    css = _css()
    assert ".topbar{\n  height:60px" in css
    assert "font-size:14.5px" in css                     # 보기 탭 이름
    assert ".clock #clock{font-size:18px" in css          # HH:MM:SS
    assert ".clock #today{font-size:11.5px" in css        # 날짜·요일
    assert re.search(r"\.summary\{display:flex;gap:12px;font-size:13px", css)
    assert re.search(r"\.summary \.s b\{font-family:var\(--mono\);font-size:15px\}", css)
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
