"""v1.0.4 인앱 업데이트 시험 — 버전 비교·플랫폼별 자산 선택·해시 확인·설치 스크립트·API.

실제 설치(Windows Setup·macOS dmg 교체)는 이 환경(Linux)에서 돌릴 수 없으므로,
스크립트가 **무엇을 하는지**와 분기(설치형/포터블/dmg), 내려받기·해시 확인, API 응답을 시험한다.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import threading
import urllib.error
from pathlib import Path

import pytest

from sdi_monitor import updater
from sdi_monitor.config import BASE_DIR, VERSION


# ---------------------------------------------------------------- 도우미
class _Resp:
    """urllib 응답 흉내 — read(n)·headers 만 있으면 된다."""

    def __init__(self, body: bytes, headers: dict | None = None):
        self._body = body
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            out, self._body = self._body, b""
            return out
        out, self._body = self._body[:n], self._body[n:]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _json_opener(payload):
    def opener(req, timeout=0):
        return _Resp(json.dumps(payload).encode())
    return opener


def _assets():
    return [
        {"name": "SDI_Monitor-Setup-v1.0.5.exe", "url": "https://example/setup.exe",
         "size": 100, "sha256": "a" * 64},
        {"name": "SDI_Monitor-v1.0.5-windows-portable.zip", "url": "https://example/p.zip",
         "size": 200, "sha256": ""},
        {"name": "SDI_Monitor-v1.0.5-macos-arm64.dmg", "url": "https://example/m.dmg",
         "size": 300, "sha256": "b" * 64},
        {"name": "SHA256SUMS-windows.txt", "url": "https://example/sums.txt", "size": 10,
         "sha256": ""},
    ]


def _release(tag="v1.0.5"):
    return {"tag_name": tag, "name": f"SDI Monitor {tag}", "body": "- 자동 업데이트",
            "html_url": "https://github.com/ju78young/Master-Control-Room/releases/tag/v1.0.5",
            "published_at": "2026-12-10T00:00:00Z", "assets": _assets()}


@pytest.fixture
def no_frozen(monkeypatch):
    monkeypatch.setattr(updater.sys, "frozen", False, raising=False)
    return monkeypatch


# ---------------------------------------------------------------- 버전
@pytest.mark.parametrize("text,want", [
    ("v1.0.4", (1, 0, 4)), ("1.0", (1, 0)), ("V2.0.10-beta", (2, 0, 10)),
    ("", ()), (None, ()), ("없음", ()),
])
def test_parse_version(text, want):
    assert updater.parse_version(text) == want


@pytest.mark.parametrize("latest,current,newer", [
    ("v1.0.5", "1.0.4", True),
    ("1.0.10", "1.0.9", True),
    ("v1.0.4", "1.0.4", False),
    ("v1.0.3", "1.0.4", False),
    ("2", "1.9.9", True),
    ("", "1.0.4", False),
])
def test_is_newer(latest, current, newer):
    assert updater.is_newer(latest, current) is newer


def test_normalize_release_keeps_digest_and_trims_notes():
    payload = _release()
    payload["body"] = "가" * 9000
    info = updater.normalize_release(payload)
    assert info["version"] == "1.0.5"
    assert info["notes"].startswith("가")
    assert info["assets"][0]["sha256"] == "a" * 64
    assert info["assets"][2]['sha256'] == "b" * 64


# ---------------------------------------------------------------- 자산 선택
def test_select_asset_macos_prefers_arm64_dmg():
    a = updater.select_asset(_assets(), "darwin", "bundle")
    assert a["name"].endswith("macos-arm64.dmg") and a["kind"] == "dmg"


def test_select_asset_windows_installer_prefers_setup_exe():
    a = updater.select_asset(_assets(), "win32", "installer")
    assert a["name"].endswith("Setup-v1.0.5.exe") and a["kind"] == "installer"


def test_select_asset_windows_portable_prefers_zip():
    a = updater.select_asset(_assets(), "win32", "portable")
    assert a["name"].endswith("-portable.zip") and a["kind"] == "portable"


def test_select_asset_falls_back_to_portable_when_no_setup():
    assets = [x for x in _assets() if "Setup" not in x["name"]]
    a = updater.select_asset(assets, "win32", "installer")
    assert a["kind"] == "portable" and a["name"].endswith(".zip")


def test_select_asset_none_for_missing_platform():
    assets = [{"name": "SDI_Monitor-Setup-v1.0.5.exe", "url": "https://example/x.exe"}]
    assert updater.select_asset(assets, "darwin", "bundle") is None
    assert updater.select_asset([], "win32", "installer") is None


def test_install_kind_source_when_not_frozen(no_frozen):
    assert updater.install_kind() == "source"


# ---------------------------------------------------------------- 최신 릴리즈 확인
def test_check_reports_new_version_and_asset():
    info = updater.check("1.0.4", system="win32", kind="installer",
                         opener=_json_opener(_release()))
    assert info["ok"] and info["has_update"]
    assert info["latest"] == "1.0.5"
    assert info["asset"]["name"].endswith("Setup-v1.0.5.exe")
    assert info["published"].startswith("2026-12-10")


def test_check_same_version_is_latest():
    info = updater.check("1.0.5", system="darwin", kind="bundle", opener=_json_opener(_release()))
    assert info["ok"] and info["has_update"] is False
    assert info["latest"] == "1.0.5"


def test_check_macos_picks_dmg():
    info = updater.check("1.0.4", system="darwin", kind="bundle", opener=_json_opener(_release()))
    assert info["asset"]["kind"] == "dmg"


def test_check_404_is_reported_not_raised():
    def opener(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
    info = updater.check("1.0.4", opener=opener)
    assert info["ok"] is False and "릴리즈가 없습니다" in info["error"]


def test_check_network_error_is_reported():
    def opener(req, timeout=0):
        raise OSError("인터넷 없음")
    info = updater.check("1.0.4", opener=opener)
    assert info["ok"] is False and "연결하지 못했습니다" in info["error"]


def test_check_without_matching_asset_explains():
    payload = _release()
    payload["assets"] = [a for a in payload["assets"] if not a["name"].endswith(".dmg")]
    info = updater.check("1.0.4", system="darwin", kind="bundle", opener=_json_opener(payload))
    assert info["ok"] and info["has_update"] and info["asset"] is None
    assert "이 운영체제에 맞는 파일이 없습니다" in info["error"]


# ---------------------------------------------------------------- 해시
def test_parse_sha256sums_handles_star_and_upper():
    text = ("ABCDEF" + "0" * 58 + "  SDI_Monitor-Setup-v1.0.5.exe\n"
            + "b" * 64 + " *SDI_Monitor-v1.0.5-windows-portable.zip\n"
            + "잘못된 줄\n")
    table = updater.parse_sha256sums(text)
    assert table["SDI_Monitor-Setup-v1.0.5.exe"] == "abcdef" + "0" * 58
    assert table["SDI_Monitor-v1.0.5-windows-portable.zip"] == "b" * 64
    assert len(table) == 2


def _write(path: Path, data: bytes) -> tuple[Path, str]:
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest()


def test_verify_download_accepts_matching_digest(tmp_path):
    p, sha = _write(tmp_path / "a.bin", b"hello")
    ok, note = updater.verify_download(p, {"name": "a.bin", "size": 5, "sha256": sha})
    assert ok and "SHA-256" in note


def test_verify_download_rejects_wrong_digest(tmp_path):
    p, _ = _write(tmp_path / "a.bin", b"hello")
    ok, note = updater.verify_download(p, {"name": "a.bin", "size": 5, "sha256": "c" * 64})
    assert not ok and "SHA-256" in note


def test_verify_download_rejects_wrong_size(tmp_path):
    p, sha = _write(tmp_path / "a.bin", b"hello")
    ok, note = updater.verify_download(p, {"name": "a.bin", "size": 9, "sha256": sha})
    assert not ok and "크기" in note


def test_verify_download_without_hash_only_checks_size(tmp_path):
    p, _ = _write(tmp_path / "a.bin", b"hello")
    ok, note = updater.verify_download(p, {"name": "a.bin", "size": 5})
    assert ok and "해시 정보 없음" in note


def test_verify_download_uses_sha256sums_file(tmp_path, monkeypatch):
    p, sha = _write(tmp_path / "SDI_Monitor-v1.0.5-macos-arm64.dmg", b"dmg")
    sums = f"{sha}  SDI_Monitor-v1.0.5-macos-arm64.dmg\n"
    monkeypatch.setattr(updater, "_get_text", lambda url, timeout: sums)
    ok, note = updater.verify_download(
        p, {"name": p.name, "size": 3},
        [{"name": "SHA256SUMS-macos.txt", "url": "https://example/s.txt"}])
    assert ok and "SHA256SUMS" in note


# ---------------------------------------------------------------- 내려받기
class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def http_dir(tmp_path):
    payload = b"x" * 6000
    (tmp_path / "a.bin").write_bytes(payload)
    handler = lambda *a, **k: _Quiet(*a, directory=str(tmp_path), **k)  # noqa: E731
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_download_asset_saves_and_reports_progress(http_dir, tmp_path):
    base, payload = http_dir
    seen = []
    asset = {"name": "a.bin", "url": base + "/a.bin", "size": len(payload)}
    out = updater.download_asset(asset, tmp_path, progress=lambda g, t: seen.append((g, t)))
    assert out.read_bytes() == payload
    assert seen and seen[-1][0] == len(payload) and seen[-1][1] == len(payload)


def test_download_asset_rejects_short_body(tmp_path):
    asset = {"name": "a.bin", "url": "https://example/a.bin"}
    opener = lambda req, timeout=0: _Resp(b"12345", {"Content-Length": "99"})  # noqa: E731
    with pytest.raises(RuntimeError, match="크기가 맞지 않습니다"):
        updater.download_asset(asset, tmp_path, opener=opener)


def test_safe_name_removes_path_parts():
    assert updater._safe_name("../../evil name.exe") == "evil_name.exe"
    assert updater._safe_name("") == "update.bin"


# ---------------------------------------------------------------- 설치 스크립트
def test_windows_installer_script_installs_silently_and_relaunches(tmp_path):
    script = updater.windows_install_script(
        "installer", r"C:\Temp\SDI_Monitor-Setup-v1.0.5.exe",
        r"C:\Program Files\SDI Monitor", r"C:\Program Files\SDI Monitor\SDI_Monitor.exe",
        4321, "1.0.5", log_path=tmp_path / "update.log")
    assert "$targetPid = 4321" in script
    # v1.0.9 — /VERYSILENT(진행 창 없음) 대신 /SILENT: 진행 창은 보이고 클릭은 필요 없다.
    assert "/SILENT" in script and "/VERYSILENT" not in script
    # 설치기가 다른 프로그램을 닫거나 다시 띄우지 않는다 (v1.0.7)
    assert "/CLOSEAPPLICATIONS" not in script and "/RESTARTAPPLICATIONS" not in script
    assert "Start-Process -FilePath $setup" in script
    assert "Start-Process -FilePath $exe" in script
    assert r"C:\Temp\SDI_Monitor-Setup-v1.0.5.exe" in script
    assert "$zip = ''" in script


def test_windows_portable_script_extracts_without_touching_data(tmp_path):
    script = updater.windows_install_script(
        "portable", "", r"D:\SDI_Monitor", r"D:\SDI_Monitor\SDI_Monitor.exe", 77, "1.0.5",
        log_path=tmp_path / "update.log",
        zip_path=r"C:\Temp\SDI_Monitor-v1.0.5-windows-portable.zip")
    assert "$setup = ''" in script
    assert "Expand-Archive" in script
    assert "robocopy $src $appDir /E /XD" in script
    assert "SDI_Monitor_Data" in script          # 설정·클립 폴더는 건드리지 않는다
    assert "SDI_Monitor-v1.0.5-windows-portable.zip" in script


def test_powershell_quotes_apostrophe():
    assert updater._ps_quote("C:\\O'Brien") == "'C:\\O''Brien'"


def test_macos_script_mounts_replaces_and_resigns():
    script = updater.macos_install_script(
        "/tmp/SDI_Monitor-v1.0.5-macos-arm64.dmg",
        "/Applications/SDI Monitor.app", 999, "1.0.5", log_path="/tmp/update.log")
    assert "hdiutil attach -nobrowse -readonly -mountpoint" in script
    assert 'ditto "$SRC" "$APP"' in script
    assert 'xattr -cr "$APP"' in script
    assert 'codesign --force --deep --sign - "$APP"' in script
    assert 'codesign --verify --deep --strict "$APP"' in script
    assert 'hdiutil detach "$MNT"' in script
    assert 'open "$APP"' in script
    assert 'kill -0 "$OLDPID"' in script          # 앱이 끝나기를 기다린다
    assert "OLDPID=999" in script
    assert "SDI Monitor.app" in script


def test_macos_script_has_backup_rollback_and_fallback_folder():
    script = updater.macos_install_script("/tmp/x.dmg", "/Applications/SDI Monitor.app",
                                          1, "1.0.5", log_path="/tmp/l.log")
    assert "백업" in script and "이전 버전으로 되돌립니다" in script
    assert "$HOME/Applications" in script


def test_build_install_script_refuses_source_run(no_frozen):
    with pytest.raises(RuntimeError, match="자동 적용"):
        updater.build_install_script({"kind": "dmg"}, "/tmp/x.dmg", "1.0.5",
                                     ctx=updater.install_context())


def test_build_install_script_writes_macos_sh(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "download_dir", lambda: tmp_path)
    ctx = {"kind": "bundle", "pid": 5, "app": "/Applications/SDI Monitor.app",
           "app_dir": "", "exe": "", "supported": True}
    p = updater.build_install_script({"kind": "dmg"}, "/tmp/x.dmg", "1.0.5", ctx=ctx)
    assert p.suffix == ".sh" and p.exists()
    assert "hdiutil attach" in p.read_text(encoding="utf-8")


def test_build_install_script_writes_windows_ps1(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "download_dir", lambda: tmp_path)
    ctx = {"kind": "portable", "pid": 5, "app": "", "app_dir": r"D:\SDI",
           "exe": r"D:\SDI\SDI_Monitor.exe", "supported": True}
    p = updater.build_install_script({"kind": "portable"}, r"C:\Temp\p.zip", "1.0.5", ctx=ctx)
    assert p.suffix == ".ps1" and p.exists()
    assert "robocopy" in p.read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------- 상태 관리
def _fake_check(**over):
    base = {"ok": True, "current": "1.0.4", "latest": "1.0.5", "has_update": True,
            "tag": "v1.0.5", "notes": "- 새 기능", "page": "https://example/release",
            "published": "2026-12-10", "error": "",
            "asset": {"name": "SDI_Monitor-v1.0.5-macos-arm64.dmg", "url": "https://example/m.dmg",
                      "size": 300, "sha256": "b" * 64, "kind": "dmg"},
            "assets": [], "install_kind": "bundle"}
    base.update(over)
    return base


def test_manager_check_sets_message(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "check", lambda *a, **k: _fake_check())
    m = updater.UpdateManager(tmp_path / "updates", current="1.0.4")
    info = m.check()
    assert info["has_update"] and m.snapshot()["state"] == "idle"
    assert "새 버전 v1.0.5" in m.snapshot()["message"]


def test_manager_check_error_state(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "check", lambda *a, **k: _fake_check(ok=False, has_update=False,
                                                                    error="연결 실패"))
    m = updater.UpdateManager(tmp_path / "updates", current="1.0.4")
    m.check()
    snap = m.snapshot()
    assert snap["state"] == "error" and "연결 실패" in snap["error"]


def test_manager_download_requires_check(tmp_path):
    m = updater.UpdateManager(tmp_path / "updates", current="1.0.4")
    res = m.start_download()
    assert res["ok"] is False and "먼저" in res["error"]


def test_manager_download_then_ready_and_dry_apply(monkeypatch, tmp_path):
    m = updater.UpdateManager(tmp_path / "updates", current="1.0.4")
    monkeypatch.setattr(updater, "check", lambda *a, **k: _fake_check())
    m.check()

    def fake_download(asset, dest_dir, progress=None):
        p = Path(dest_dir) / "SDI_Monitor-v1.0.5-macos-arm64.dmg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"dmg")
        if progress:
            progress(3, 3)
        return p

    monkeypatch.setattr(updater, "download_asset", fake_download)
    monkeypatch.setattr(updater, "verify_download", lambda *a, **k: (True, "SHA-256 확인"))
    assert m.start_download()["ok"]
    m.thread.join(timeout=5)
    snap = m.snapshot()
    assert snap["state"] == "ready" and snap["progress"] == 100.0
    assert "SHA-256 확인" in snap["verified"]

    monkeypatch.setattr(updater, "download_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "install_context", lambda: {
        "kind": "bundle", "pid": 5, "app": "/Applications/SDI Monitor.app",
        "app_dir": "", "exe": "", "supported": True, "reason": ""})
    res = m.apply(dry_run=True)
    assert res["ok"] and res["dry_run"] and res["script"].endswith(".sh")


def test_manager_download_verification_failure_marks_error(monkeypatch, tmp_path):
    m = updater.UpdateManager(tmp_path / "updates", current="1.0.4")
    monkeypatch.setattr(updater, "check", lambda *a, **k: _fake_check())
    m.check()

    def fake_download(asset, dest_dir, progress=None):
        p = Path(dest_dir) / "x.dmg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"bad")
        return p

    monkeypatch.setattr(updater, "download_asset", fake_download)
    monkeypatch.setattr(updater, "verify_download", lambda *a, **k: (False, "SHA-256이 다릅니다"))
    m.start_download()
    m.thread.join(timeout=5)
    snap = m.snapshot()
    assert snap["state"] == "error" and "SHA-256" in snap["error"]


def test_manager_apply_before_download(monkeypatch, tmp_path):
    m = updater.UpdateManager(tmp_path / "updates", current="1.0.4")
    assert m.apply()["ok"] is False


# ---------------------------------------------------------------- API
@pytest.fixture(scope="module")
def api():
    from fastapi.testclient import TestClient
    from sdi_monitor.server import create_app
    app = create_app()
    return TestClient(app), app


def test_api_update_info(api):
    client, app = api
    j = client.get("/api/update/info").json()
    assert j["ok"] and j["current"] == VERSION
    assert j["page"].startswith("https://github.com/ju78young/Master-Control-Room")
    assert "kind" in j["context"]


def test_api_update_check(api, monkeypatch):
    client, app = api
    monkeypatch.setattr(updater, "check", lambda *a, **k: _fake_check())
    j = client.get("/api/update/check").json()
    assert j["ok"] and j["has_update"] and j["latest"] == "1.0.5"
    assert app.state.updates.snapshot()["state"] == "idle"


def test_api_update_download_without_check(api):
    client, app = api
    app.state.updates.info = None
    j = client.post("/api/update/download").json()
    assert j["ok"] is False and "먼저" in j["error"]


def test_api_update_apply_before_download(api):
    client, app = api
    app.state.updates.state = "idle"
    j = client.post("/api/update/apply").json()
    assert j["ok"] is False


def test_api_update_status_shape(api):
    client, _ = api
    j = client.get("/api/update/status").json()
    for key in ("state", "progress", "message", "context", "current"):
        assert key in j


# ---------------------------------------------------------------- 화면·문서·빌드
def test_index_header_has_version_and_update_button():
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="btn-update"' in html and "업데이트 확인" in html
    assert 'id="app-ver"' in html and f"v{VERSION}" in html
    assert 'id="upd-latest"' in html and 'id="upd-progress"' in html


def test_index_has_mac_first_run_guide():
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    assert 'xattr -cr "/Applications/SDI Monitor.app"' in html
    assert 'codesign --force --deep --sign -' in html
    assert "손상되었기 때문에 열 수 없습니다" in html
    assert 'id="upd-copy"' in html


def test_app_js_calls_update_api():
    js = (BASE_DIR / "static" / "app.js").read_text(encoding="utf-8")
    for need in ("/api/update/check", "/api/update/download", "/api/update/apply",
                 "/api/update/status", "applyUpdate", "renderUpdateStatus"):
        assert need in js, need


def test_readme_documents_update_flow_and_mac_guide():
    text = (BASE_DIR / "README.md").read_text(encoding="utf-8")
    assert f"SDI_Monitor-Setup-v{VERSION}.exe" in text
    assert "업데이트 확인" in text and "SHA-256" in text
    assert "xattr -cr" in text and "codesign --force --deep --sign -" in text


def test_release_notes_v104_exists():
    notes = (BASE_DIR / "RELEASE_NOTES_v1.0.4.md").read_text(encoding="utf-8")
    assert "자동 업데이트" in notes and "미검증" in notes


def test_release_workflow_asset_names_match_updater():
    """업데이터가 고르는 파일 이름이 릴리즈에 실제로 올라가는 이름과 같아야 한다."""
    wf = (BASE_DIR / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "SDI_Monitor-Setup-v*.exe" in wf
    assert "SDI_Monitor-v*-windows-portable.zip" in wf
    assert "SDI_Monitor-v*-macos-arm64.dmg" in wf
    # 이름 규칙이 바뀌면 아래 상수도 같이 바꿔야 한다.
    assert updater.SETUP_MARK in "sdi_monitor-setup-v1.0.5.exe"
    assert updater.PORTABLE_MARK in "SDI_Monitor-v1.0.5-windows-portable.zip".lower()
    assert updater.MAC_MARK in "SDI_Monitor-v1.0.5-macos-arm64.dmg".lower()
