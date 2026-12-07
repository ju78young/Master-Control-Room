"""v1.1.0 시험 — 로컬 파일 찾기·일괄 넣기, 데모 신호 강제 끊김, 토큰만으로 텔레그램 연결.

이번 판에서 늘어난 것

  1) `POST /api/system/pick-file` — 조정실 PC의 OS 파일 선택 창으로 감시할 영상을 고른다
     (pywebview → 윈도우 PowerShell → macOS osascript → tkinter 순). 여러 개 선택 지원.
     대화상자를 띄울 수 없는 환경(헤드리스·CI)은 예외 대신 `ok:False`+사유를 돌려준다.
  2) `POST /api/input/bulk-file` — 고른 파일을 여러 채널에 한 번에(같은 파일=동일 소스,
     또는 순서대로 매핑). 화면의 채널 체크박스가 이 API를 쓴다.
  3) `POST /api/channels/{ch}/demo-cut` · `POST /api/demo-cut` — 채널 신호를 실제로 끊긴
     것처럼 만든다. 무신호 1초 → 1등급 장애 → 판정 → 텔레그램([시험])까지 실제 흐름.
  4) `POST /api/telegram/discover` — Bot Token 하나로 getMe·getUpdates를 거쳐 chat_id를
     찾아 저장한다. 아직 메시지가 없으면 봇 링크(t.me/…)와 함께 안내를 돌려준다.
  5) `GET /api/telegram/history` — 앱이 보낸 알람 기록 + 봇이 받은 메시지(내장 텔레그램 창).

실제 데스크톱 OS 대화상자와 실제 텔레그램 서버 전송은 이 환경에서 확인할 수 없어,
전자는 가짜 대화상자로, 후자는 로컬 가짜 텔레그램 서버로 검증한다(보고서에 구분해 적는다).
화면은 `tools/verify_v110_ui.py`가 실제 Chromium으로 눌러 본다.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from sdi_monitor import filepick, server as server_mod
from sdi_monitor.config import BASE_DIR, SAMPLES_DIR, STORAGE, VERSION, Config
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
def plain_client(store):
    """수명(lifespan) 없이 만든 앱 — 엔진·수신 스레드 없이 API 계약만 본다."""
    app = create_app(Config())
    app.state.config.settings["telegram"]["mock"] = True
    return TestClient(app), app


@pytest.fixture
def engine_client(store):
    """수명까지 돌린 앱 — 8채널이 실제 샘플을 받아 장애·알람 흐름을 만든다."""
    cfg = Config()
    cfg.settings["telegram"].update({"mock": True, "enabled": True, "min_grade": 2})
    app = create_app(cfg)
    with TestClient(app) as client:
        yield client, app


def wait_until(fn, timeout: float = 30.0, interval: float = 0.25):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    return last


def channel_of(client, ch: int) -> dict:
    state = client.get("/api/state").json()
    return next((c for c in state["channels"] if c["ch"] == ch), {})


# ---------------------------------------------------------------- 1) 파일 선택기 단위
def _ok_backend(paths):
    def _fn(multiple, title, directory, kinds):
        return list(paths)
    return _fn


def _none_backend(multiple, title, directory, kinds):
    return None


def _cancel_backend(multiple, title, directory, kinds):
    return False


def test_pick_files_uses_first_available_backend(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    res = filepick.pick_files(backend=[("none", _none_backend), ("ok", _ok_backend([str(f)]))])
    assert res["ok"] and res["method"] == "ok"
    assert res["paths"] == [str(f.resolve())]
    assert res["count"] == 1


def test_pick_files_headless_gives_clear_error():
    err = {"ok": False}
    res = filepick.pick_files(backend=[("none", _none_backend)])
    assert res == {**err, "canceled": False, "path": "", "paths": [], "count": 0,
                   "method": "", "error": res["error"]}
    assert "파일 선택 창을 열 수 없습니다" in res["error"]


def test_pick_files_cancel_is_not_an_error():
    res = filepick.pick_files(backend=[("x", _cancel_backend)])
    assert res["ok"] is False and res["canceled"] is True
    assert "취소" in res["error"]


def test_pick_files_drops_missing_files(tmp_path):
    real = tmp_path / "real.mp4"
    real.write_bytes(b"x")
    folder = tmp_path / "dir"
    folder.mkdir()
    res = filepick.pick_files(backend=[("ok", _ok_backend(
        [str(tmp_path / "gone.mp4"), str(folder), str(real)]))])
    assert res["paths"] == [str(real.resolve())], res


def test_pick_files_multiple_flag_reaches_backend(tmp_path):
    seen = {}

    def _fn(multiple, title, directory, kinds):
        seen.update(multiple=multiple, title=title, kinds=kinds)
        return [str(tmp_path / "a.mp4")]

    (tmp_path / "a.mp4").write_bytes(b"x")
    filepick.pick_files(multiple=True, title="여러 개", kinds=["video"], backend=[("x", _fn)])
    assert seen["multiple"] is True and seen["title"] == "여러 개" and seen["kinds"] == ["video"]


def test_backend_order_puts_pywebview_first():
    names = [name for name, _ in filepick.backend_order()]
    assert names[0] == "pywebview"
    assert "tkinter" in names


def test_windows_dialog_script_is_complete(monkeypatch):
    """윈도우 대화상자 스크립트 — 여러 개 선택·필터·UTF-8 출력이 모두 들어가야 한다."""
    monkeypatch.setattr(filepick.sys, "platform", "win32")
    monkeypatch.setattr(filepick.shutil, "which",
                        lambda name: "powershell.exe" if name in ("powershell", "pwsh") else None)
    seen = {}

    class Done:
        returncode = 0
        stdout = "C:\\영상\\ch1.mp4\n"
        stderr = ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen["kw"] = kw
        seen["script"] = Path(cmd[-1]).read_text(encoding="utf-8-sig")
        return Done()

    monkeypatch.setattr(filepick.subprocess, "run", fake_run)
    out = filepick._pick_powershell(multiple=True, title="감시할 영상", directory="", kinds=["video"])
    assert out == ["C:\\영상\\ch1.mp4"]
    script = seen["script"]
    assert "System.Windows.Forms.OpenFileDialog" in script
    assert "$dlg.Multiselect = $true" in script
    assert "*.mp4" in script and "모든 파일|*.*" in script
    assert "[Console]::OutputEncoding" in script           # 한글 경로가 깨지지 않게
    assert seen["cmd"][0] == "powershell.exe" and "-File" in seen["cmd"]
    assert seen["kw"]["encoding"] == "utf-8"
    assert not Path(seen["cmd"][-1]).exists()               # 임시 스크립트는 지운다


def test_macos_dialog_script_allows_multiple(monkeypatch):
    monkeypatch.setattr(filepick.sys, "platform", "darwin")
    monkeypatch.setattr(filepick.shutil, "which", lambda name: "osascript" if name == "osascript" else None)
    seen = {}

    class Done:
        returncode = 0
        stdout = "/Users/me/ch1.mp4\n"
        stderr = ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return Done()

    monkeypatch.setattr(filepick.subprocess, "run", fake_run)
    out = filepick._pick_osascript(multiple=True, title="영상", directory="", kinds=["video"])
    assert out == ["/Users/me/ch1.mp4"]
    script = seen["cmd"][-1]
    assert "with multiple selections allowed" in script
    assert "POSIX path of" in script


# ---------------------------------------------------------------- 2) 파일 선택 API
def test_pick_file_api_returns_paths(plain_client):
    client, app = plain_client
    picked = [str(SAMPLES_DIR / "ch1.mp4"), str(SAMPLES_DIR / "ch2.mp4")]
    calls = {}

    def fake(multiple=True, title="", directory="", kinds=None):
        calls.update(multiple=multiple, title=title)
        return {"ok": True, "paths": picked, "path": picked[0], "count": 2,
                "method": "fake", "error": "", "canceled": False}

    app.state.pick_files = fake
    r = client.post("/api/system/pick-file", json={"multiple": True, "title": "시험"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] and j["paths"] == picked and j["count"] == 2
    assert calls["multiple"] is True and calls["title"] == "시험"


def test_pick_file_api_unavailable_returns_json_not_500(plain_client):
    client, app = plain_client

    def fake(**kw):
        return {"ok": False, "canceled": False, "paths": [], "path": "", "count": 0,
                "method": "", "error": "이 환경에서는 파일 선택 창을 열 수 없습니다"}

    app.state.pick_files = fake
    r = client.post("/api/system/pick-file", json={})
    assert r.status_code == 200
    assert r.json()["ok"] is False and "열 수 없습니다" in r.json()["error"]


def test_pick_file_api_remote_is_forbidden(plain_client, monkeypatch):
    client, _ = plain_client
    monkeypatch.setattr(server_mod, "_is_local", lambda req: False)
    r = client.post("/api/system/pick-file", json={})
    assert r.status_code == 403


# ---------------------------------------------------------------- 3) 일괄 넣기
def test_bulk_file_same_source_on_many_channels(engine_client):
    client, app = engine_client
    wait_until(lambda: all(c["status"] == "ok" for c in client.get("/api/state").json()["channels"]))
    path = str(SAMPLES_DIR / "ch3.mp4")
    r = client.post("/api/input/bulk-file",
                    json={"channels": [1, 2, 3], "paths": [path], "mode": "same"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["summary"] == {"ok": 3, "fail": 0}, j
    for ch in (1, 2, 3):
        c = channel_of(client, ch)
        assert c["source_full"] == path
        assert c["kind"] == "file"
    assert {m["ch"] for m in j["mapping"]} == {1, 2, 3}


def test_bulk_file_sequential_mapping(engine_client):
    client, _ = engine_client
    paths = [str(SAMPLES_DIR / f"ch{i}.mp4") for i in (4, 5, 6)]
    j = client.post("/api/input/bulk-file",
                    json={"channels": [4, 5, 6], "paths": paths, "mode": "map"}).json()
    assert j["ok"], j
    for ch, path in zip((4, 5, 6), paths):
        assert channel_of(client, ch)["source_full"] == path


def test_bulk_file_map_with_too_few_files_reports_error(engine_client):
    client, _ = engine_client
    paths = [str(SAMPLES_DIR / "ch1.mp4")]
    j = client.post("/api/input/bulk-file",
                    json={"channels": [1, 2], "paths": paths, "mode": "map"}).json()
    assert j["ok"] is False
    assert j["summary"]["ok"] == 1 and j["summary"]["fail"] == 1
    assert any(e.get("ch") == 2 for e in j["errors"])


def test_bulk_file_rejects_unknown_channel_and_empty(engine_client):
    client, _ = engine_client
    r = client.post("/api/input/bulk-file", json={"channels": [], "paths": ["x"]})
    assert r.status_code == 400
    r = client.post("/api/input/bulk-file", json={"channels": [1], "paths": []})
    assert r.status_code == 400


# ---------------------------------------------------------------- 4) 데모 신호 끊김
def test_demo_cut_drives_diagram_and_telegram(engine_client):
    client, app = engine_client
    engine = app.state.engine
    assert wait_until(lambda: all(c["status"] == "ok"
                                  for c in client.get("/api/state").json()["channels"]),
                      timeout=40), "샘플 채널이 정상이 되지 않았습니다"

    r = client.post("/api/channels/8/demo-cut", json={"on": True})
    assert r.status_code == 200, r.text
    assert r.json()["demo_cut"] is True

    # ① 멀티뷰어 상태 — 1등급 무신호
    def faulted():
        c = channel_of(client, 8)
        return c if c.get("status") == "fault" else None

    ch8 = wait_until(faulted, timeout=8)
    assert ch8, "데모 끊김 뒤 무신호 장애가 잡히지 않았습니다"
    assert ch8["demo_cut"] is True
    assert any(i["type"] == "nosignal" for i in ch8["issues"])
    assert "nosignal" in ch8["forced"]

    # ② 판정 — 계통도 마지막 구간(MUX OUT)이 원인으로 올라온다
    inc = wait_until(lambda: client.get("/api/state").json().get("latest_incident"), timeout=10)
    assert inc and inc["ch"] == 8 and inc["grade"] == 1
    assert inc["test"] is True and "[시험]" in inc["label_display"]
    assert "MUX OUT" in inc["verdict"]["cause"], inc["verdict"]
    assert inc["verdict"]["action"]

    # ③ 텔레그램 — 시험 모드 발송 기록이 남고 본문에 [시험] 표시
    sent = wait_until(lambda: [r for r in engine.notifier.history(20)
                               if r["method"] == "sendMessage" and "[시험]" in (r.get("text") or "")],
                      timeout=10)
    assert sent, engine.notifier.history(20)
    assert sent[0]["ok"] is True

    # ④ 복구 — 신호가 돌아오면 장애가 닫힌다
    assert client.post("/api/channels/8/demo-cut", json={"on": False}).status_code == 200
    assert wait_until(lambda: channel_of(client, 8).get("status") == "ok", timeout=10)
    closed = wait_until(lambda: next((i for i in client.get("/api/incidents").json()["incidents"]
                                      if i["id"] == inc["id"] and i["status"] == "종료"), None),
                        timeout=10)
    assert closed, "복구 뒤에도 장애가 닫히지 않았습니다"
    assert engine.demo_cuts() == []


def test_demo_cut_all_and_clear(engine_client):
    client, app = engine_client
    wait_until(lambda: all(c["status"] == "ok"
                           for c in client.get("/api/state").json()["channels"]), timeout=40)
    j = client.post("/api/demo-cut", json={"channels": [1, 2], "on": True}).json()
    assert j["ok"] and j["applied"] == [1, 2] and j["demo_cuts"] == [1, 2]
    assert all(c["demo_cut"] for c in client.get("/api/state").json()["channels"] if c["ch"] in (1, 2))
    client.post("/api/faults/clear")
    assert app.state.engine.demo_cuts() == []


def test_demo_cut_unknown_channel(plain_client):
    client, _ = plain_client
    r = client.post("/api/channels/99/demo-cut", json={"on": True})
    assert r.status_code == 404


# ---------------------------------------------------------------- 5) 텔레그램 자동 연결
class FakeTelegram(BaseHTTPRequestHandler):
    mode = "chat"          # chat | empty | bad_token
    seen: list[str] = []

    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        FakeTelegram.seen.append(path)
        if path.endswith("/getMe"):
            if FakeTelegram.mode == "bad_token":
                return self._json({"ok": False, "error_code": 401,
                                   "description": "Unauthorized"})
            return self._json({"ok": True, "result": {
                "id": 42, "first_name": "SDI", "last_name": "알림봇", "username": "sdi_alarm_bot"}})
        if path.endswith("/getUpdates"):
            if FakeTelegram.mode == "empty":
                return self._json({"ok": True, "result": []})
            return self._json({"ok": True, "result": [
                {"update_id": 1, "message": {
                    "message_id": 11, "date": 1796600000,
                    "text": "/start", "chat": {"id": 777, "type": "private",
                                                "first_name": "장부장"},
                    "from": {"first_name": "장부장", "username": "jang"}}}]})
        return self._json({"ok": False, "description": "unknown method"})

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def fake_tg():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _tg_config(app, base):
    app.state.config.settings["telegram"].update({"api_base": base, "mock": False,
                                                  "bot_token": "", "chat_id": "",
                                                  "bot_username": ""})


def test_telegram_discover_needs_one_message_first(plain_client, fake_tg):
    client, app = plain_client
    _tg_config(app, fake_tg)
    FakeTelegram.mode = "empty"
    j = client.post("/api/telegram/discover", json={"token": "123:ABC"}).json()
    assert j["ok"] is False and j["need_message"] is True
    assert j["bot"]["username"] == "sdi_alarm_bot"
    assert j["link"] == "https://t.me/sdi_alarm_bot"
    assert "한 번" in j["message"]
    assert app.state.config.settings["telegram"]["chat_id"] == ""


def test_telegram_discover_saves_chat_id(plain_client, fake_tg):
    client, app = plain_client
    _tg_config(app, fake_tg)
    FakeTelegram.mode = "chat"
    j = client.post("/api/telegram/discover", json={"token": "123:ABC"}).json()
    assert j["ok"] is True and j["saved"] is True, j
    tg = app.state.config.settings["telegram"]
    assert tg["chat_id"] == "777" and tg["bot_token"] == "123:ABC"
    assert tg["bot_username"] == "sdi_alarm_bot" and tg["enabled"] is True
    assert j["chat"]["name"] == "장부장"


def test_telegram_discover_bad_token(plain_client, fake_tg):
    client, app = plain_client
    _tg_config(app, fake_tg)
    FakeTelegram.mode = "bad_token"
    j = client.post("/api/telegram/discover", json={"token": "999:BAD"}).json()
    assert j["ok"] is False and "토큰" in j["error"]
    assert app.state.config.settings["telegram"]["chat_id"] == ""


def test_telegram_discover_empty_token(plain_client):
    client, _ = plain_client
    j = client.post("/api/telegram/discover", json={}).json()
    assert j["ok"] is False and "Bot Token" in j["error"]


def test_telegram_history_shows_sent_and_messages(plain_client, fake_tg):
    client, app = plain_client
    FakeTelegram.mode = "chat"
    _tg_config(app, fake_tg)
    app.state.config.settings["telegram"].update({"mock": True, "enabled": True,
                                                  "chat_id": "777", "bot_token": "123:ABC",
                                                  "bot_username": "sdi_alarm_bot"})
    app.state.engine.notifier.send_text("[SDI 출력 감시] 테스트 발송")
    j = client.get("/api/telegram/history?limit=10").json()
    assert j["ok"]
    assert j["sent"] and j["sent"][0]["ok"] is True
    assert j["sent"][0]["method"] == "sendMessage"
    assert "테스트 발송" in j["sent"][0]["text"]
    assert j["messages"] and j["messages"][0]["chat_id"] == "777"
    assert j["messages"][0]["text"] == "/start"
    assert j["bot"]["username"] == "sdi_alarm_bot"


def test_telegram_history_without_token_is_empty_not_error(plain_client):
    client, _ = plain_client
    j = client.get("/api/telegram/history").json()
    assert j["ok"] and j["sent"] == [] and j["messages"] == []
    assert "Bot Token" in j["messages_error"]


# ---------------------------------------------------------------- 6) 화면·버전
def test_version_bumped_to_1_1_0():
    """v1.1.0의 기능이 살아 있다는 표시 — **고정값은 두지 않는다**.

    판이 올라가도 같은 규칙을 보도록 버전 문자열은 config·포장이 서로 맞는지만 본다.
    지금 판의 고정값은 tests/test_v111.py가 본다.
    """
    assert VERSION.count(".") == 2
    assert f'"{VERSION}"' in (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(
        encoding="utf-8-sig")


def test_static_contains_v110_controls():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for token in ('id="demo-strip"', 'id="demo-chips"', 'id="demo-all"', 'id="demo-restore"',
                  'id="tgwin"', 'id="tg-sent"', 'id="tg-msgs"', 'id="tgwin-test"',
                  'id="as-pick"', 'id="btn-telegram"'):
        assert token in html, token
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    for token in ("/api/system/pick-file", "/api/input/bulk-file", "/api/demo-cut",
                  "/api/telegram/discover", "/api/telegram/history",
                  "bulkApplyFiles", "discoverTelegram", "renderDemoBar", "data-in-pick"):
        assert token in js, token
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    for token in (".demo-strip", ".chk-list", ".tgwin-box", ".cell-demo"):
        assert token in css, token


def test_packaging_versions_match():
    """포장 세 곳(config·version_info·iss)이 같은 버전을 가리키는지 — 고정값 없이."""
    txt = (BASE_DIR / "packaging" / "windows" / "version_info.txt").read_text(encoding="utf-8-sig")
    ver4 = "(" + ", ".join(VERSION.split(".") + ["0"]) + ")"
    assert f"filevers={ver4}" in txt and f"StringStruct('ProductVersion', '{VERSION}')" in txt
    iss = (BASE_DIR / "packaging" / "windows" / "SDI_Monitor.iss").read_text(encoding="utf-8-sig")
    assert f'#define MyAppVersion "{VERSION}"' in iss
    assert (BASE_DIR / f"RELEASE_NOTES_v{VERSION}.md").exists()


def test_packaging_files_have_no_double_bom():
    """BOM이 두 번 들어가면 Inno Setup이 “Text is not inside a section”으로 빌드를 중단한다.

    (v1.1.0 첫 빌드에서 실제로 이렇게 실패해 회귀 시험으로 남깁니다.)
    """
    bom = b"\xef\xbb\xbf"
    for rel in ("packaging/windows/SDI_Monitor.iss",
                "packaging/windows/version_info.txt"):
        head = (BASE_DIR / rel).read_bytes()[:6]
        assert not head.startswith(bom + bom), f"{rel}에 BOM이 두 번 있습니다"
