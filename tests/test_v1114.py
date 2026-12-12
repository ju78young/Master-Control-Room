"""v1.1.14 — 메뉴 중복 정리 · 로고감지 이름 · 제작자 표시.

강제 장애·이력·설정이 좌측 메뉴바와 우측 상단 버튼에 두 번씩 나와 있었다.
사용자 기준으로 정리했다: 강제 장애·이력은 좌측 메뉴바에만, 설정은 우측
상단에만 남긴다. 메뉴 위치가 '오른쪽'일 때(메뉴바가 숨겨짐)만 [메뉴] 버튼을
보여 드로어를 열고, 그때는 드로어 탭에 설정이 있어 우측 설정 버튼을 숨긴다.
드로어 안 탭은 오른쪽 모드에서만 보이므로 두 벌이 동시에 나오지 않는다.

정상·주의·장애 표시를 크게 하고, 알람 켜기/끄기 버튼을 상단 바에 새로
만들었다. 끄면 텔레그램·알람 팝업만 멈추고 판정·클립 저장은 계속되며,
설정은 settings.json에 저장돼 다시 켜도 유지된다.

'프로그램 모드' 표시는 '로고감지 켜기/끄기'로 바꿨다(동작·내부 이름은 그대로).
화면 아래쪽 구석에 '제작: Jang Juyoung'을 넣었다.
"""
from __future__ import annotations

import re

from sdi_monitor.config import BASE_DIR, VERSION

STATIC = BASE_DIR / "static"
PANELS = ("input", "channels", "rules", "history", "fault", "logo")


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")


def test_version_1114():
    assert VERSION == "1.1.14"
    assert ">v1.1.14</span>" in _read("index.html")


def test_no_duplicate_menu_buttons():
    """강제 장애·이력은 좌측에만, 설정은 우측에만 한 벌씩 있어야 한다."""
    html = _read("index.html")
    js = _read("app.js")
    for element_id in ("btn-fault", "btn-history"):
        assert f'id="{element_id}"' not in html, element_id
        assert element_id not in js, element_id
    # 설정 버튼은 우측 상단에 하나만, 좌측 메뉴바에는 없다
    assert html.count('id="btn-settings"') == 1
    menubar = html.split('id="menubar"')[1].split('id="demo-strip"')[0]
    assert 'data-panel="settings"' not in menubar
    assert "safeBind('#btn-settings', () => openDrawer('settings'))" in js


def test_menubar_has_each_panel_once():
    html = _read("index.html")
    menubar = html.split('id="menubar"')[1].split('id="demo-strip"')[0]
    for panel in PANELS:
        assert menubar.count(f'data-panel="{panel}"') == 1, panel


def test_drawer_tabs_only_visible_in_right_mode():
    """드로어 탭은 오른쪽 모드에서만 보여 메뉴바와 동시에 나오지 않는다."""
    css = _read("style.css")
    assert ".drawer .drawer-tabs{display:none}" in css
    assert "body.menu-right .drawer .drawer-tabs{display:flex}" in css
    assert "body.menu-right .menubar{display:none}" in css


def test_menu_open_button_only_in_right_mode():
    """오른쪽 모드에서는 [메뉴] 버튼으로 드로어를 열 수 있어야 한다."""
    html = _read("index.html")
    css = _read("style.css")
    js = _read("app.js")
    assert 'id="btn-menu-open"' in html
    assert "#btn-menu-open{display:none}" in css
    assert "body.menu-right #btn-menu-open{display:inline-flex}" in css
    assert "safeBind('#btn-menu-open'" in js
    # 바깥쪽 클릭 닫기가 [메뉴] 버튼 클릭을 가로채지 않는다
    assert "#menubar [data-panel], #btn-menu-off, #btn-menu-open, #btn-settings" in js
    # 오른쪽 모드에서는 드로어 탭에 설정이 있어 우측 설정 버튼을 숨긴다
    assert "body.menu-right #btn-settings{display:none}" in css


def test_logo_detection_label_not_program_mode():
    """화면 문구에 '프로그램 모드'가 없고 '로고감지'로 표시한다."""
    html = _read("index.html")
    js = _read("app.js")
    assert "프로그램 모드" not in html
    assert "프로그램 모드" not in js
    assert "로고감지: 꺼짐" in html
    assert "'로고감지: 켜짐'" in js and "'로고감지: 꺼짐'" in js
    assert "로고감지 켜짐일 때만" in js
    # 동작은 그대로 — 내부 이름·API는 바꾸지 않는다
    assert "logo_program_mode" in js
    assert "/api/logo/program" in js


def test_maker_name_visible():
    html = _read("index.html")
    assert "제작: Jang Juyoung" in html
    assert re.search(r'class="maker"[^>]*>제작: Jang Juyoung<', html)


def test_status_labels_big():
    """정상·주의·장애 표시가 멀리서도 보이게 커야 한다."""
    css = _read("style.css")
    assert ".summary{display:flex;gap:8px;font-size:16px" in css
    assert ".summary .s b{font-family:var(--mono);font-size:22px" in css
    assert ".st-text{font-weight:800;font-size:16px" in css
    assert ".b-grade{font-weight:800;font-size:16px" in css


def test_alarm_toggle_button_big_in_topbar():
    html = _read("index.html")
    css = _read("style.css")
    js = _read("app.js")
    assert 'id="btn-alarm-toggle"' in html
    assert "알람 켜짐" in html
    assert ".btn.alarm-toggle{font-size:16px;font-weight:800" in css
    assert "safeBind('#btn-alarm-toggle'" in js
    assert "fetch('/api/alarm'" in js
    # 알람 꺼짐이면 1등급 팝업(독 자동 열기)을 하지 않는다
    assert "S.alarmOn !== false) S.alarmOpen = true" in js


def test_alarm_off_blocks_telegram_but_keeps_judgment(tmp_path=None):
    """알람을 끄면 텔레그램만 멈추고, 설정은 저장돼 유지된다."""
    from sdi_monitor.config import Config

    cfg = Config.__new__(Config)
    cfg.settings = {"alerts": {}}
    saved = {}
    import sdi_monitor.config as cfgmod

    orig = cfgmod.save_json
    cfgmod.save_json = lambda path, data: saved.update(data)
    try:
        cfg.settings_file = "settings.json"
        assert cfg.alarm_on() is True  # 기본은 켜짐
        assert cfg.set_alarm_on(False) is False
        assert cfg.alarm_on() is False
        assert saved["alerts"]["alarm_on"] is False  # 저장돼 다시 켜도 유지
        assert cfg.set_alarm_on(True) is True
    finally:
        cfgmod.save_json = orig

    engine_src = (BASE_DIR / "sdi_monitor" / "engine.py").read_text(encoding="utf-8")
    assert 'inc["notified"] = "알람 꺼짐"' in engine_src
    assert '"alarm_on": self.config.alarm_on()' in engine_src
    server_src = (BASE_DIR / "sdi_monitor" / "server.py").read_text(encoding="utf-8")
    assert '@app.post("/api/alarm")' in server_src
