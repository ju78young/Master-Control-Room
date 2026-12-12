"""v1.1.1 시험 — FFmpeg 내장(찾는 순서·실행 확인)과 macOS 파일 선택 창 수정.

이번 판에서 늘어난 것

  1) **앱에 묶인 FFmpeg** — `imageio-ffmpeg` 휠의 정적 바이너리를 requirements·spec에 넣어
     `.exe`·`.dmg`에 함께 배포한다. `sysenv.find_ffmpeg_source()`가
     설정 경로 → 환경변수 → 앱 `bin/` → PATH → **앱 내장** → 일반 설치 경로 순으로 찾고,
     `단계별 출처`를 돌려준다. `.app` 안에서 실행 비트가 빠져도 `chmod`로 살린다.
  2) **설치 점검(`--self-check`)** 에 `FFmpeg(영상·SDI)` 항목 — 묶인 바이너리가 실제로
     실행되는지(`ffmpeg -version`)까지 본다. 빌드 CI가 이 점검을 통과해야 배포된다.
  3) **macOS 파일 선택 창** — pywebview에 `file_types`를 넘기지 않고(맥은 모든 파일 선택),
     osascript의 `choose file of type`(확장자가 아니라 UTI를 받는다)을 뺐다. 예전 코드는
     `of type {"mp4"}`로 인해 창 안이 전부 회색이 되어 아무것도 고를 수 없었다.
  4) SDI 보드(DeckLink) 안내 분리 — 묶인 FFmpeg에는 `--enable-decklink`가 없으므로
     “찾지 못했습니다”가 아니라 “간이 빌드라 DeckLink 입력이 없다”로 정확히 알린다.

실제 macOS 대화상자·실제 DeckLink 보드는 이 환경(Linux)에서 띄울 수 없어,
대화상자는 가짜 창/가짜 subprocess로 계약을, FFmpeg는 **정말 실행**해서 확인한다.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import filepick, sysenv
from sdi_monitor.config import BASE_DIR, SAMPLES_DIR, STORAGE, VERSION, Config
from sdi_monitor.server import create_app

STATIC = BASE_DIR / "static"


# ------------------------------------------------------------------ 공통
@pytest.fixture(autouse=True)
def _clear_caches():
    """`lru_cache`가 앞 시험의 결과를 물려주지 않게 매 시험 비운다."""
    sysenv.bundled_ffmpeg.cache_clear()
    sysenv.ffmpeg_version.cache_clear()
    yield
    sysenv.bundled_ffmpeg.cache_clear()
    sysenv.ffmpeg_version.cache_clear()


@pytest.fixture
def no_system_ffmpeg(monkeypatch):
    """시스템 ffmpeg가 없는 맥·윈도우 설치 환경을 흉내 낸다(PATH·일반 경로 모두 비움)."""
    monkeypatch.setattr(sysenv.shutil, "which", lambda name, *a, **k: None)
    monkeypatch.setattr(sysenv, "IS_MAC", False)
    monkeypatch.setattr(sysenv, "IS_WINDOWS", False)
    monkeypatch.delenv("SDI_MONITOR_FFMPEG", raising=False)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("SDI_MONITOR_HOME", str(tmp_path / "home"))
    old = STORAGE.root
    STORAGE.set_root(tmp_path / "data")
    yield tmp_path / "data"
    STORAGE.set_root(old)


# ------------------------------------------------------------------ 1) 버전·포장
def test_version_bumped_to_1_1_1():
    assert VERSION == "1.1.10"


def test_requirements_has_imageio_ffmpeg():
    req = (BASE_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^imageio-ffmpeg", req, re.M), "requirements.txt에 imageio-ffmpeg가 없습니다"


def test_spec_bundles_imageio_ffmpeg():
    spec = (BASE_DIR / "SDI_Monitor.spec").read_text(encoding="utf-8")
    assert "imageio_ffmpeg" in spec
    # 세 패키지 모두 collect_all로 모은다(데이터·숨은 import).
    m = re.search(r"for _pkg in \(([^)]*)\)", spec)
    assert m and "imageio_ffmpeg" in m.group(1)


def test_packaging_versions_match_current():
    vi = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8")
    iss = (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8")
    assert f"StringStruct('FileVersion', '{VERSION}')" in vi
    assert f"StringStruct('ProductVersion', '{VERSION}')" in vi
    assert f'#define MyAppVersion "{VERSION}"' in iss


# ------------------------------------------------------------------ 2) FFmpeg 찾기
def test_configured_path_wins(tmp_path):
    exe = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    path, source = sysenv.find_ffmpeg_source(str(exe))
    assert path == str(exe)
    assert source == sysenv.SOURCE_CONFIGURED


def test_env_var_used_when_no_configured(tmp_path, monkeypatch):
    exe = tmp_path / "ffmpeg"
    exe.write_text("", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("SDI_MONITOR_FFMPEG", str(exe))
    monkeypatch.setattr(sysenv.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(sysenv, "IS_MAC", False)
    monkeypatch.setattr(sysenv, "IS_WINDOWS", False)
    path, source = sysenv.find_ffmpeg_source()
    assert path == str(exe) and source == sysenv.SOURCE_ENV


def test_app_bin_ffmpeg_used(monkeypatch, tmp_path):
    """앱 폴더 bin/ffmpeg — 빌드가 따로 넣어 둔 바이너리."""
    from sdi_monitor import sysenv as se

    # 플랫폼 깃발을 먼저 고정한 뒤 파일 이름을 만든다(윈도우 CI에서도 같게 돌아가게).
    monkeypatch.setattr(se, "IS_MAC", False)
    monkeypatch.setattr(se, "IS_WINDOWS", False)
    monkeypatch.setattr(se, "bundle_dir", lambda: tmp_path)
    monkeypatch.setattr(se.shutil, "which", lambda *a, **k: None)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "ffmpeg"
    exe.write_text("", encoding="utf-8")
    exe.chmod(0o755)
    path, source = se.find_ffmpeg_source()
    assert path == str(exe) and source == se.SOURCE_APP_BIN


def runnable_ffmpeg(tmp_path: Path) -> Path:
    """이 환경에서 실제로 도는 ffmpeg(시험용) — 94MB 바이너리를 복사하지 않고 **링크**한다.

    `/tmp`가 작은 환경(128MB tmpfs)에서도 돌게 하려는 것이다. 윈도우에서 링크를 못 만들면
    (권한) 복사로 물러난다.
    """
    src = sysenv.bundled_ffmpeg()
    if not src:
        pytest.skip("imageio-ffmpeg 바이너리가 없습니다")
    suffix = ".exe" if src.lower().endswith(".exe") else ""
    dst = tmp_path / f"ffmpeg{suffix}"
    try:
        dst.symlink_to(src)
    except (OSError, NotImplementedError):
        import shutil as _sh

        _sh.copyfile(src, dst)
        dst.chmod(0o755)
    return dst


def test_bundled_ffmpeg_is_used_when_nothing_else(no_system_ffmpeg, tmp_path, monkeypatch):
    """시스템에 ffmpeg가 없어도(맥·윈도우 설치 직후) 묶인 바이너리로 찾아진다."""
    fake = runnable_ffmpeg(tmp_path)
    monkeypatch.setattr(sysenv, "bundled_ffmpeg", lambda: str(fake))
    path, source = sysenv.find_ffmpeg_source()
    assert path == str(fake)
    assert source == sysenv.SOURCE_BUNDLED
    # 경고 문구가 아니라 실제 경로를 돌려주므로 화면에 “찾지 못했습니다”가 뜨지 않는다.
    assert sysenv.find_ffmpeg() == str(fake)


def test_bundled_ffmpeg_makes_executable_copy(tmp_path, monkeypatch):
    """맥 `.app` 안 데이터 파일은 실행 비트가 빠질 수 있다 — **번들은 건드리지 않고**

    사용자 폴더에 사본을 만들어 쓴다(chmod로 서명을 깨지 않는다).
    """
    if os.name == "nt":
        pytest.skip("윈도우는 실행 비트 개념이 다릅니다")
    data = tmp_path / "ffmpeg-data"
    data.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    data.chmod(0o644)
    assert not os.access(data, os.X_OK)
    cache = tmp_path / "cache"
    monkeypatch.setenv("SDI_MONITOR_FFMPEG_CACHE", str(cache))

    class FakeImageIO:
        @staticmethod
        def get_ffmpeg_exe():
            return str(data)

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", FakeImageIO)
    got = sysenv.bundled_ffmpeg()
    assert got and got != str(data), got
    assert os.access(got, os.X_OK)
    assert data.stat().st_mode & 0o111 == 0, "번들 파일의 모드가 바뀌었습니다(서명이 깨집니다)"
    # 다시 부르면 같은 사본을 재사용한다(매번 94MB를 복사하지 않는다).
    sysenv.bundled_ffmpeg.cache_clear()
    assert sysenv.bundled_ffmpeg() == got

def test_bundled_ffmpeg_dir_fallback(tmp_path, monkeypatch):
    """얼린 앱에서 `importlib.resources` 조회가 실패해도 `imageio_ffmpeg/binaries`를 직접 찾는다."""
    if os.name == "nt":
        pytest.skip("실행 비트 시험은 POSIX에서")
    want = "macos" if sysenv.IS_MAC else ("win" if sysenv.IS_WINDOWS else "linux")
    bindir = tmp_path / "imageio_ffmpeg" / "binaries"
    bindir.mkdir(parents=True)
    exe = bindir / f"ffmpeg-{want}-x86_64-v1.0"
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setattr(sysenv, "bundle_dir", lambda: tmp_path)
    monkeypatch.setenv("SDI_MONITOR_FFMPEG_CACHE", str(tmp_path / "cache"))

    class Boom:
        @staticmethod
        def get_ffmpeg_exe():
            raise RuntimeError("resources lookup failed")

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", Boom)
    assert sysenv.bundled_ffmpeg() == str(exe)


def test_bundled_ffmpeg_actually_runs():
    """이 환경에서 묶인 FFmpeg가 **정말 실행되는지** — '경로만 있음'으로 통과하지 않는다."""
    exe = sysenv.bundled_ffmpeg()
    if not exe:
        pytest.skip("imageio-ffmpeg 바이너리가 없습니다")
    ver = sysenv.ffmpeg_version(exe)
    assert ver.lower().startswith("ffmpeg version"), ver
    info = sysenv.ffmpeg_info()
    assert info["path"]
    assert info["version"]


def test_bundled_ffmpeg_decodes_sample_video():
    """묶인 FFmpeg가 실제 영상을 열 수 있는지(장치 없이 가능한 범위의 실증)."""
    import subprocess

    exe = sysenv.bundled_ffmpeg()
    samples = sorted(SAMPLES_DIR.glob("*.mp4"))
    if not exe or not samples:
        pytest.skip("FFmpeg 또는 샘플 영상이 없습니다")
    p = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-i", str(samples[0]),
                        "-frames:v", "1", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=60, **sysenv.spawn_kwargs())
    assert p.returncode == 0, p.stderr[-400:]


def test_ffmpeg_info_reports_source_and_hint(monkeypatch, tmp_path):
    fake = runnable_ffmpeg(tmp_path)
    monkeypatch.setattr(sysenv, "bundled_ffmpeg", lambda: str(fake))
    monkeypatch.setattr(sysenv.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(sysenv, "IS_MAC", False)
    monkeypatch.setattr(sysenv, "IS_WINDOWS", False)
    monkeypatch.delenv("SDI_MONITOR_FFMPEG", raising=False)
    info = sysenv.ffmpeg_info()
    assert info["bundled"] is True
    assert "DeckLink" in info["decklink_hint"]


def test_find_ffmpeg_returns_none_when_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(sysenv, "bundle_dir", lambda: tmp_path / "empty")
    monkeypatch.setattr(sysenv, "bundled_ffmpeg", lambda: None)
    monkeypatch.setattr(sysenv.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(sysenv, "IS_MAC", False)
    monkeypatch.setattr(sysenv, "IS_WINDOWS", False)
    monkeypatch.delenv("SDI_MONITOR_FFMPEG", raising=False)
    assert sysenv.find_ffmpeg() is None


# ------------------------------------------------------------------ 3) 설치 점검
def test_selfcheck_has_ffmpeg_item(capsys):
    from sdi_monitor.selfcheck import run_self_check

    run_self_check(Config())
    out = capsys.readouterr().out
    assert "FFmpeg(영상·SDI)" in out
    line = [ln for ln in out.splitlines() if "FFmpeg(영상·SDI)" in ln][0]
    if sysenv.bundled_ffmpeg():
        assert "[확인]" in line, line
    else:
        assert "[실패]" in line, line


def test_selfcheck_fails_when_bundled_missing(monkeypatch):
    from sdi_monitor.selfcheck import _ffmpeg

    monkeypatch.setattr(sysenv, "bundled_ffmpeg", lambda: None)
    with pytest.raises(FileNotFoundError):
        _ffmpeg()


# ------------------------------------------------------------------ 4) API
def test_api_reports_ffmpeg(store):
    app = create_app(Config())
    c = TestClient(app)
    j = c.get("/api/system/ffmpeg").json()
    assert set(j) >= {"path", "source", "version", "bundled", "decklink_hint"}
    assert VERSION == "1.1.10"


# ------------------------------------------------------------------ 5) DeckLink 안내
def test_decklink_error_separates_bundled_build(monkeypatch):
    from sdi_monitor import decklink

    monkeypatch.setattr(decklink, "find_ffmpeg", lambda *a, **k: "/bundle/ffmpeg")
    monkeypatch.setattr(decklink, "_is_bundled", lambda exe: True)
    monkeypatch.setattr(decklink, "run_ffmpeg_probe",
                        lambda args, exe, timeout=12.0: (1, "Unknown input format: 'decklink'"))
    res = decklink.list_devices()
    assert res["ok"] is False
    assert "DeckLink 입력이 없습니다" in res["error"]
    assert "로컬 파일" in res["error"]


def test_decklink_error_for_full_build(monkeypatch):
    from sdi_monitor import decklink

    monkeypatch.setattr(decklink, "find_ffmpeg", lambda *a, **k: "/opt/homebrew/bin/ffmpeg")
    monkeypatch.setattr(decklink, "_is_bundled", lambda exe: False)
    monkeypatch.setattr(decklink, "run_ffmpeg_probe",
                        lambda args, exe, timeout=12.0: (1, "Unknown input format: 'decklink'"))
    res = decklink.list_devices()
    assert "--enable-decklink" in res["error"]
    assert "묶" not in res["error"]


def test_decklink_not_found_message_mentions_bundle(monkeypatch):
    from sdi_monitor import decklink

    monkeypatch.setattr(decklink, "find_ffmpeg", lambda *a, **k: None)
    res = decklink.list_devices()
    assert "FFmpeg를 찾지 못했습니다" in res["error"]


# ------------------------------------------------------------------ 6) 파일 선택 창 필터
def test_exts_video_and_all_do_not_mix():
    """`video + all`을 합치면 예전엔 `*.mp4;…;*`가 되어 NSOpenPanel이 전부 막혔다."""
    assert filepick._exts(["video", "all"]) == ["*"]
    assert filepick._exts(["all"]) == ["*"]
    exts = filepick._exts(["video"])
    assert "*.mp4" in exts and "*.mkv" in exts and "*.webm" in exts
    assert len(exts) == len(set(exts))


def test_video_ok_case_insensitive(tmp_path):
    a = tmp_path / "A.MP4"
    a.write_bytes(b"")
    b = tmp_path / "메모.txt"
    b.write_bytes(b"")
    assert filepick.video_ok(str(a)) is True
    assert filepick.video_ok(str(b)) is False
    assert filepick.video_ok(str(tmp_path / "noext")) is False


def test_osascript_script_has_no_extension_type_filter():
    """`of type {"mp4"}`는 확장자가 아니라 UTI를 받는다 — 남아 있으면 창이 전부 회색이 된다."""
    one = filepick._osascript_source("감시할 영상 파일 선택", "", False)
    many = filepick._osascript_source("여러 채널에 넣을 영상 파일 선택", "/Users/me/Movies", True)
    for s in (one, many):
        assert "of type" not in s
        assert "theTypes" not in s
        assert "choose file" in s
    assert "with multiple selections allowed" in many
    assert 'default location POSIX file "/Users/me/Movies"' in many
    assert "repeat with f in theFiles" in many
    assert "return POSIX path of theFile" in one
    # 제목의 한글이 이스케이프되지 않고 그대로 들어간다(애플스크립트 문자열)
    assert "감시할 영상 파일 선택" in one


def test_osascript_pick_parses_multiple_paths(tmp_path, monkeypatch):
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mov"
    for p in (a, b):
        p.write_bytes(b"")
    monkeypatch.setattr(filepick.sys, "platform", "darwin")
    monkeypatch.setattr(filepick.shutil, "which", lambda name: "/usr/bin/osascript")

    class P:
        returncode = 0
        stdout = f"{a}\n{b}\n"
        stderr = ""

    calls = {}

    def fake_run(cmd, **kw):
        calls["cmd"] = cmd
        return P()

    monkeypatch.setattr(filepick.subprocess, "run", fake_run)
    out = filepick._pick_osascript(multiple=True, title="t", directory="", kinds=["video"])
    assert out == [str(a), str(b)]
    assert calls["cmd"][0] == "osascript"
    assert "of type" not in calls["cmd"][2]


def test_macos_pywebview_gets_no_file_filter(tmp_path, monkeypatch):
    """맥(NSOpenPanel)에서는 확장자 필터를 넘기지 않는다 — 넘기면 영상까지 막힌다."""
    from sdi_monitor import desktop

    a = tmp_path / "a.mp4"
    a.write_bytes(b"")
    seen = {}

    class FakeWindow:
        def create_file_dialog(self, dialog_type, **kwargs):
            seen.update(kwargs)
            return [str(a)]

    class FakeWebview:
        OPEN_DIALOG = object()

    monkeypatch.setattr(desktop, "_WINDOW", FakeWindow(), raising=False)
    monkeypatch.setattr(desktop, "webview_module", lambda: FakeWebview)
    monkeypatch.setattr(filepick.sys, "platform", "darwin")

    out = filepick._pick_pywebview(multiple=True, title="t", directory="", kinds=["video"])
    assert out == [str(a)]
    assert "file_types" not in seen
    assert seen["allow_multiple"] is True


def test_windows_pywebview_keeps_extension_filter(tmp_path, monkeypatch):
    from sdi_monitor import desktop

    a = tmp_path / "a.mp4"
    a.write_bytes(b"")
    seen = {}

    class FakeWindow:
        def create_file_dialog(self, dialog_type, **kwargs):
            seen.update(kwargs)
            return [str(a)]

    class FakeWebview:
        OPEN_DIALOG = object()

    monkeypatch.setattr(desktop, "_WINDOW", FakeWindow(), raising=False)
    monkeypatch.setattr(desktop, "webview_module", lambda: FakeWebview)
    monkeypatch.setattr(filepick.sys, "platform", "win32")

    out = filepick._pick_pywebview(multiple=False, title="t", directory="C:\\", kinds=["video"])
    assert out == [str(a)]
    ft = seen["file_types"]
    assert ft[0].startswith("영상 파일 (")
    assert "*.mp4" in ft[0] and ";" in ft[0]
    assert seen["directory"] == "C:\\"


def test_windows_filter_string_matches_pywebview_grammar():
    """pywebview의 `parse_file_type` 정규식과 같은 모양인지(설치돼 있으면 그 함수로 직접)."""
    exts = filepick._exts(["video"])
    s = f"영상 파일 ({';'.join(exts)})"
    try:
        from webview.util import parse_file_type           # pywebview가 있을 때
    except Exception:                                       # 없으면 같은 규칙으로 확인
        pat = r"^([\w ]+)\((\*(?:\.(?:\w+|\*))*(?:;\*(?:\.(?:\w+|\*))*)*)\)$"
        m = re.match(pat, s)
        assert m, f"pywebview 파일 필터 문법에 맞지 않습니다: {s}"
        assert m.group(1).strip() == "영상 파일"
        assert m.group(2).count(";") == len(exts) - 1
    else:
        desc, got = parse_file_type(s)
        assert desc.strip() == "영상 파일"
        assert [e.lstrip("*.") for e in got.split(";")] == [e.lstrip("*.") for e in exts]


def test_pick_files_warns_on_non_video(tmp_path):
    txt = tmp_path / "메모.txt"
    txt.write_bytes(b"")
    res = filepick.pick_files(
        multiple=True, kinds=["video"],
        backend=[("fake", lambda **kw: [str(txt)])])
    assert res["ok"] is True
    assert res["paths"] == [str(txt)]
    assert "영상 확장자가 아닌" in res["warning"]


def test_pick_files_no_warning_for_video(tmp_path):
    vid = tmp_path / "a.MP4"
    vid.write_bytes(b"")
    res = filepick.pick_files(multiple=False, kinds=["video"],
                              backend=[("fake", lambda **kw: [str(vid)])])
    assert res["ok"] is True and res["warning"] == ""


def test_pick_file_api_includes_warning(store, tmp_path, monkeypatch):
    txt = tmp_path / "a.txt"
    txt.write_bytes(b"")
    app = create_app(Config())
    app.state.pick_files = lambda **kw: {"ok": True, "canceled": False, "path": str(txt),
                                         "paths": [str(txt)], "count": 1, "method": "fake",
                                         "error": "", "warning": "영상 확장자가 아닌 파일도 있습니다"}
    c = TestClient(app)
    j = c.post("/api/system/pick-file", json={"multiple": True}).json()
    assert j["ok"] is True and "영상 확장자가 아닌" in j["warning"]


# ------------------------------------------------------------------ 7) 화면·문서
def test_static_mentions_bundled_ffmpeg():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "앱에 들어 있는 FFmpeg" in js
    assert "DeckLink" in js


def test_release_notes_v111_has_mac_command():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.1.md").read_text(encoding="utf-8")
    assert "imageio-ffmpeg" in notes
    assert "macOS" in notes
    # 실제 번들 이름 그대로의 첫 설치 명령
    assert 'xattr -cr "/Applications/SDI Monitor.app"' in notes
    assert 'codesign --force --deep --sign - "/Applications/SDI Monitor.app"' in notes


def test_readme_has_mac_command_and_bundle_name():
    readme = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    assert 'xattr -cr "/Applications/SDI Monitor.app"' in readme
    assert "SDI Monitor.app" in readme
    assert "FFmpeg" in readme


def test_spec_bundle_name_is_sdi_monitor_app():
    """맥 안내 명령이 쓰는 실제 번들 이름 — 빌드 정의와 같아야 한다."""
    spec = (BASE_DIR / "SDI_Monitor.spec").read_text(encoding="utf-8")
    assert 'name="SDI Monitor.app"' in spec
