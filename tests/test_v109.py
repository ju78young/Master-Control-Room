"""v1.0.9 시험 — 윈도우 인앱 자동 업데이트가 “내려받기만 되고 무반응”이 되지 않게.

이번 판이 고친 것

  1) 설치 스크립트를 띄울 때 `DETACHED_PROCESS`(UAC·진행 창이 데스크톱에서 떨어져 나감) 대신
     `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`을 쓴다 — 콘솔만 숨기고 UAC 창은 보인다.
  2) 설치기는 `/SILENT`(진행 창 보임, 클릭 불필요)로 띄우고, UAC 거부·권한 오류·파일 잠금·
     비정상 종료 코드에서 오류 창(Windows Forms → WScript.Shell)으로 사유·파일·로그 경로를
     알리며 받은 파일 폴더를 연다. 끝나면 설치된 실행 파일의 버전까지 확인한다.
  3) 앱이 끝난 뒤 파일 잠금이 풀릴 때까지(PID 종료 + 짧은 유예 + 파일 열기 확인) 기다린다.
  4) 업데이트 적용 뒤 종료는 `desktop.shutdown`과 같은 길 — `instance.json` 정리 + 4초 워치독.
  5) `Program Files` 밖(`%LOCALAPPDATA%\\Programs` 등)에 설치형으로 깔린 경우도 언인스톨러
     (`unins000.exe`)로 설치형을 판별한다.
  6) 화면에 **내려받은 파일 경로**와 **[폴더 열기]**(`POST /api/update/open-folder`, 로컬만) 추가
     — Windows `explorer /select,` · macOS `open -R`.

화면에서 실제로 눌러 보는 검증은 `tools/verify_v109_ui.py`가 한다.
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import desktop, instance, server as server_mod, updater
from sdi_monitor.config import BASE_DIR, STORAGE, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


@pytest.fixture
def store(tmp_path, monkeypatch):
    """데이터 폴더를 시험용 임시 폴더로 — 실제 runtime/을 건드리지 않는다."""
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield tmp_path / "data"
    STORAGE.set_root(old)


@pytest.fixture
def freeze(monkeypatch):
    """묶음 실행(.exe) 흉내 — sys.frozen·sys.executable을 바꾼다."""
    def _freeze(exe_path):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(exe_path), raising=False)
        return exe_path
    return _freeze


@pytest.fixture
def app_client(store):
    """업데이트 API 시험용 앱 — 수명(lifespan)은 돌리지 않는다(엔진·수신 스레드 없이)."""
    app = create_app(Config())
    app.state.config.settings["telegram"]["mock"] = True
    return TestClient(app), app


# ---------------------------------------------------------------- 1) 설치 형태 판별
def test_install_kind_program_files_is_installer(freeze, tmp_path):
    exe = tmp_path / "Program Files" / "SDI Monitor" / "SDI_Monitor.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    freeze(exe)
    assert updater.install_kind("win32") == "installer"


def test_install_kind_localappdata_with_uninstaller_is_installer(freeze, tmp_path):
    """Program Files 밖(사용자 폴더)에 설치형으로 깔려도 설치형으로 본다 — v1.0.9."""
    exe = tmp_path / "AppData" / "Local" / "Programs" / "SDI Monitor" / "SDI_Monitor.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    (exe.parent / "unins000.exe").write_bytes(b"x")
    freeze(exe)
    assert updater.install_kind("win32") == "installer"


def test_install_kind_numbered_uninstaller_is_installer(freeze, tmp_path):
    exe = tmp_path / "Tools" / "SDI" / "SDI_Monitor.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    (exe.parent / "unins001.exe").write_bytes(b"x")
    freeze(exe)
    assert updater.install_kind("win32") == "installer"


def test_install_kind_portable_without_uninstaller(freeze, tmp_path):
    exe = tmp_path / "SDI" / "SDI_Monitor.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    freeze(exe)
    assert updater.install_kind("win32") == "portable"


def test_install_kind_uninstaller_dat_only_is_not_installer(freeze, tmp_path):
    """언인스톨러 실행 파일이 없고 기록(.dat)만 있으면 설치형으로 보지 않는다."""
    exe = tmp_path / "SDI" / "SDI_Monitor.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    (exe.parent / "unins000.dat").write_bytes(b"x")
    freeze(exe)
    assert updater.install_kind("win32") == "portable"


def test_install_kind_source_when_not_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert updater.install_kind("win32") == "source"


def test_install_kind_macos_bundle(freeze, tmp_path):
    exe = tmp_path / "SDI Monitor.app" / "Contents" / "MacOS" / "SDI_Monitor"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    freeze(exe)
    assert updater.install_kind("darwin") == "bundle"


# ---------------------------------------------------------------- 2) 프로세스 띄우기
def test_windows_creation_flags_hide_console_but_keep_uac_prompts():
    flags = updater.windows_creation_flags()
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    assert flags & create_no_window
    assert flags & new_group
    # DETACHED_PROCESS(0x8)가 다시 들어가면 UAC·진행 창이 뜨지 못한다.
    assert not flags & detached


def test_launch_install_script_uses_create_no_window(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "_IS_WINDOWS", True)
    monkeypatch.setattr(updater, "_IS_MAC", False)
    seen: dict = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            seen["args"] = list(args)
            seen["kwargs"] = kwargs

    monkeypatch.setattr(updater.subprocess, "Popen", FakePopen)
    script = tmp_path / "sdi-monitor-update-v1.0.9.ps1"
    script.write_text("Write-Log 'x'", encoding="utf-8")
    updater.launch_install_script(script)

    assert seen["kwargs"]["creationflags"] == updater.windows_creation_flags()
    assert seen["args"][0] == "powershell" and "-File" in seen["args"]
    assert str(script) in seen["args"]
    assert seen["kwargs"]["stdout"] == subprocess.DEVNULL


def test_launch_install_script_macos_uses_bash(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "_IS_WINDOWS", False)
    monkeypatch.setattr(updater, "_IS_MAC", True)
    seen: dict = {}

    class FakePopen:
        def __init__(self, args, **kwargs):
            seen["args"] = list(args)
            seen["kwargs"] = kwargs

    monkeypatch.setattr(updater.subprocess, "Popen", FakePopen)
    script = tmp_path / "sdi-monitor-update-v1.0.9.sh"
    script.write_text("#!/bin/bash\n", encoding="utf-8")
    updater.launch_install_script(script)
    assert seen["args"] == ["/bin/bash", str(script)]
    assert seen["kwargs"]["start_new_session"] is True
    if os.name != "nt":                         # 윈도우에는 실행 비트가 없다
        assert script.stat().st_mode & 0o111    # 실행 권한


# ---------------------------------------------------------------- 3) 설치 스크립트 내용
def _script(kind="installer", version="1.0.9"):
    return updater.windows_install_script(
        kind,
        r"C:\Temp\SDI_Monitor-Setup-v1.0.9.exe" if kind == "installer" else "",
        r"C:\Users\a\AppData\Local\Programs\SDI Monitor",
        r"C:\Users\a\AppData\Local\Programs\SDI Monitor\SDI_Monitor.exe",
        4321, version, log_path=r"C:\Users\a\Data\runtime\update.log",
        zip_path=(r"C:\Temp\SDI_Monitor-v1.0.9-windows-portable.zip"
                  if kind == "portable" else None))


def test_installer_script_runs_silent_with_progress_and_uac():
    script = _script()
    assert "'/SILENT'" in script and "/VERYSILENT" not in script
    assert "'/NORESTART'" in script and "'/SUPPRESSMSGBOXES'" in script
    assert "/CLOSEAPPLICATIONS" not in script          # 다른 프로그램은 건드리지 않는다
    assert "-Verb RunAs" in script                     # UAC 창을 띄운다
    assert "-Verb RunAs -ErrorAction Stop" in script   # UAC 거부도 catch로 잡는다
    assert "('/LOG=' + $setupLog)" in script           # Inno 자체 로그도 남긴다


def test_installer_script_waits_for_process_and_file_lock():
    script = _script()
    assert "$targetPid = 4321" in script
    assert "Get-Process -Id $targetPid" in script
    assert "Start-Sleep -Milliseconds 800" in script   # 종료 뒤 짧은 유예
    assert "Wait-FileUnlocked $exe 10" in script
    assert "[System.IO.FileShare]::None" in script     # 파일 잠금 확인


def test_installer_script_shows_error_dialog_with_reason_and_logs():
    script = _script()
    assert "System.Windows.Forms.MessageBox" in script
    assert "WScript.Shell" in script and ".Popup(" in script      # Forms가 없을 때 대체
    assert "1223" in script and "사용자 계정 컨트롤(UAC)" in script
    assert "3010" in script                                       # 다시 시작 필요는 성공으로 본다
    assert "설치 로그: $setupLog" in script and "업데이트 로그: $log" in script
    # Inno 로그는 update.log 옆에 남긴다.
    assert r"C:\Users\a\Data\runtime\setup-v1.0.9.log" in script


def test_installer_script_reveals_downloaded_file_on_failure():
    script = _script()
    assert "function Open-Folder" in script
    assert "'/select,\"" in script                     # 탐색기에서 파일을 골라 보여 준다
    assert "Open-Folder $setup" in script              # 실패하면 받은 파일 폴더로 안내


def test_installer_script_verifies_installed_version():
    script = _script()
    assert "VersionInfo.ProductVersion" in script
    assert "$inst.StartsWith('1.0.9')" in script
    assert "이전 버전이 그대로입니다" in script
    assert "Start-Process -FilePath $exe" in script    # 실패해도 이전 버전은 다시 띄운다


def test_portable_script_reports_unzip_and_robocopy_failures():
    script = _script("portable")
    assert "$setup = ''" in script
    assert "Expand-Archive -LiteralPath $zip" in script and "catch" in script
    assert "robocopy $src $appDir /E /XD" in script
    assert "if ($rc -ge 8)" in script and "파일을 바꾸지 못했습니다" in script
    assert "SDI_Monitor_Data" in script                # 설정·클립 폴더는 건드리지 않는다


def test_scripts_have_no_leftover_fstring_braces():
    for kind in ("installer", "portable"):
        script = _script(kind)
        assert "{{" not in script and "}}" not in script
        assert script.count("{") == script.count("}")


def test_windows_failure_text_maps_codes():
    assert "UAC" in updater.windows_failure_text(1223)
    assert "치명적인 오류" in updater.windows_failure_text(3)
    assert "취소" in updater.windows_failure_text(5)
    assert "알 수 없는 오류(종료 코드 999)" == updater.windows_failure_text(999)
    assert "알 수 없는 오류" in updater.windows_failure_text("메모")


# ---------------------------------------------------------------- 4) 폴더 열기
def test_reveal_command_selects_file_on_windows(tmp_path):
    f = tmp_path / "SDI_Monitor-Setup-v1.0.9.exe"
    f.write_bytes(b"x")
    cmd = updater.reveal_command(f, "win32")
    assert cmd[0] == "explorer" and cmd[1] == f"/select,{f}"


def test_reveal_command_opens_folder_when_file_is_gone(tmp_path):
    f = tmp_path / "gone.exe"
    cmd = updater.reveal_command(f, "win32")
    assert cmd == ["explorer", str(tmp_path)]


def test_reveal_command_uses_open_r_on_macos(tmp_path):
    f = tmp_path / "SDI_Monitor-v1.0.9-macos-arm64.dmg"
    f.write_bytes(b"x")
    assert updater.reveal_command(f, "darwin") == ["open", "-R", str(f)]


def test_reveal_in_folder_runs_the_command(monkeypatch, tmp_path):
    f = tmp_path / "SDI_Monitor-Setup-v1.0.9.exe"
    f.write_bytes(b"x")
    seen: dict = {}
    monkeypatch.setattr(updater.subprocess, "Popen", lambda args, **kw: seen.setdefault("args", list(args)))
    ok, note = updater.reveal_in_folder(f, "win32")
    assert ok is True and seen["args"] == ["explorer", f"/select,{f}"]
    assert str(f) in note


def test_reveal_in_folder_without_path():
    ok, note = updater.reveal_in_folder("")
    assert ok is False and "내려받" in note


def test_reveal_in_folder_reports_missing_folder(tmp_path):
    ok, note = updater.reveal_in_folder(tmp_path / "no" / "such" / "dir" / "x.exe")
    assert ok is False and "폴더가 없습니다" in note


def test_reveal_in_folder_reports_launch_failure(monkeypatch, tmp_path):
    f = tmp_path / "a.exe"
    f.write_bytes(b"x")

    def boom(args, **kw):
        raise OSError("탐색기를 실행할 수 없습니다")

    monkeypatch.setattr(updater.subprocess, "Popen", boom)
    ok, note = updater.reveal_in_folder(f, "win32")
    assert ok is False and "폴더를 열지 못했습니다" in note


# ---------------------------------------------------------------- 5) 관리자 상태
def test_snapshot_includes_downloaded_path_and_folder(store):
    m = updater.UpdateManager(store / "updates", current="1.0.8")
    target = store / "updates" / "SDI_Monitor-Setup-v1.0.9.exe"
    m.downloaded = str(target)
    snap = m.snapshot()
    assert snap["downloaded"].endswith("SDI_Monitor-Setup-v1.0.9.exe")
    assert snap["folder"] == str(target.parent)


def test_reveal_downloaded_requires_a_file(store):
    m = updater.UpdateManager(store / "updates", current="1.0.8")
    res = m.reveal_downloaded()
    assert res["ok"] is False and "내려받" in res["error"]


def test_reveal_downloaded_uses_the_downloaded_path(store, monkeypatch):
    m = updater.UpdateManager(store / "updates", current="1.0.8")
    f = store / "updates" / "SDI_Monitor-Setup-v1.0.9.exe"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x")
    m.downloaded = str(f)
    called: list = []

    def fake_reveal(path):
        called.append(str(path))
        return True, "파일 위치를 열었습니다"

    monkeypatch.setattr(updater, "reveal_in_folder", fake_reveal)
    res = m.reveal_downloaded()
    assert res["ok"] is True and res["path"] == str(f) and called == [str(f)]


# ---------------------------------------------------------------- 6) API
def test_api_open_folder_is_local_only(app_client, monkeypatch, tmp_path):
    client, app = app_client
    target = tmp_path / "SDI_Monitor-Setup-v1.0.9.exe"
    target.write_bytes(b"x")
    app.state.updates.downloaded = str(target)
    seen: list = []
    monkeypatch.setattr(updater, "reveal_in_folder",
                        lambda path: (seen.append(str(path)) or True, "파일 위치를 열었습니다"))

    j = client.post("/api/update/open-folder").json()
    assert j["ok"] is True and j["path"] == str(target)
    assert seen == [str(target)]


def test_api_open_folder_rejects_remote_even_with_remote_control(app_client, monkeypatch):
    client, app = app_client
    app.state.updates.downloaded = "/tmp/whatever.exe"
    app.state.config.settings["web"]["allow_remote_control"] = True
    monkeypatch.setattr(server_mod, "_is_local", lambda req: False)
    monkeypatch.setattr(updater, "reveal_in_folder",
                        lambda path: (_ for _ in ()).throw(AssertionError("원격에서 열면 안 된다")))
    r = client.post("/api/update/open-folder")
    assert r.status_code == 403
    assert "조정실 PC" in r.json()["detail"]


def test_api_open_folder_without_download(app_client):
    client, app = app_client
    app.state.updates.downloaded = ""
    j = client.post("/api/update/open-folder").json()
    assert j["ok"] is False and "내려받" in j["error"]


def test_api_status_exposes_downloaded_path(app_client):
    client, app = app_client
    target = Path("/tmp") / "SDI_Monitor-Setup-v1.0.9.exe"
    app.state.updates.downloaded = str(target)
    j = client.get("/api/update/status").json()
    assert j["downloaded"] == str(target)
    assert j["folder"] == str(target.parent)


# ---------------------------------------------------------------- 7) 업데이트 뒤 종료
def test_restart_after_update_clears_instance_and_exits(store):
    """적용 뒤 종료가 desktop.shutdown과 같은 길(instance.json 정리·워치독)을 타는지."""
    instance.write_instance(8080, version="1.0.8")
    assert instance.read_instance() is not None

    class Eng:
        def stop(self):
            pass

    class Srv:
        should_exit = False

    srv = Srv()
    exits: list = []
    shutdown = functools.partial(desktop.shutdown, exit_func=exits.append)
    server_mod._restart_after_update(Eng(), delay=0, server=srv, shutdown_func=shutdown)

    assert exits == [0]
    assert srv.should_exit is True
    assert instance.read_instance() is None          # 죽은 흔적을 남기지 않는다


def test_restart_after_update_falls_back_when_shutdown_fails(store, monkeypatch):
    called: dict = {}
    monkeypatch.setattr(server_mod.os, "_exit", lambda code: called.setdefault("code", code))

    class Eng:
        def stop(self):
            called["stop"] = True

    def boom(**kwargs):
        raise RuntimeError("정리 실패")

    server_mod._restart_after_update(Eng(), delay=0, shutdown_func=boom)
    assert called["stop"] is True and called["code"] == 0


def test_apply_endpoint_starts_restart_with_server(app_client, monkeypatch, tmp_path):
    """적용 성공 시 _restart_after_update에 서버 객체를 넘긴다(창 닫기와 같은 정리)."""
    client, app = app_client
    seen: dict = {}

    def fake_restart(engine, delay=1.5, server=None, shutdown_func=None):
        seen["engine"] = engine
        seen["server"] = server

    monkeypatch.setattr(server_mod, "_restart_after_update", fake_restart)
    monkeypatch.setattr(app.state.updates, "apply", lambda dry_run=False: {"ok": True})

    j = client.post("/api/update/apply").json()
    assert j["ok"] is True
    for _ in range(40):
        if seen:
            break
        __import__("time").sleep(0.05)
    assert seen.get("server") is app.state.server


# ---------------------------------------------------------------- 8) 화면
def test_update_ui_shows_downloaded_path_and_folder_button():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert 'id="upd-file"' in html and 'id="upd-file-path"' in html and 'id="upd-open"' in html
    assert "내려받은 파일" in html and "폴더 열기" in html
    assert "/api/update/open-folder" in js
    assert "function openUpdFolder" in js and "function showUpdFile" in js
    assert "showUpdFile(incidentText(j.downloaded, '', 1000), true)" in js
    assert ".upd-file" in css


# ---------------------------------------------------------------- 9) 버전·문서
def test_version_is_1_0_9():
    """v1.0.9의 결함이 살아 있다는 표시로 배포 이름이 같은 규칙을 쓰는지 본다.

    판이 올라가도 같은 규칙을 보도록 고정값은 두지 않는다 — v1.1.0 고정값은
    tests/test_v110.py가 본다.
    """
    assert f'VERSION = "{VERSION}"' in (BASE_DIR / "sdi_monitor" / "config.py").read_text(encoding="utf-8")
    assert f'"{VERSION}"' in (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(
        encoding="utf-8-sig")
    info = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8-sig")
    nums = tuple(str(n) for n in (VERSION.split(".") + ["0", "0"])[:4])
    assert "filevers=(" + ", ".join(nums) + ")" in info
    assert f"'FileVersion', '{VERSION}'" in info
    assert (BASE_DIR / "RELEASE_NOTES_v1.0.9.md").exists()


def test_release_notes_explain_windows_installer_fix():
    text = (BASE_DIR / "RELEASE_NOTES_v1.0.9.md").read_text(encoding="utf-8")
    for needle in ("CREATE_NO_WINDOW", "DETACHED_PROCESS", "/SILENT", "UAC", "폴더 열기",
                   "update.log", "instance.json", "unins000.exe", "explorer /select"):
        assert needle in text, needle


def test_readme_lists_current_assets_and_notes():
    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    for name in (f"SDI_Monitor-Setup-v{VERSION}.exe",
                 f"SDI_Monitor-v{VERSION}-windows-portable.zip",
                 f"SDI_Monitor-v{VERSION}-macos-arm64.dmg"):
        assert name in text, name
    assert f"RELEASE_NOTES_v{VERSION}.md" in text
