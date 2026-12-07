"""v1.1.0 화면 검증 — 실제 Chromium으로 파일 찾기·일괄 적용·데모 신호 끊김·텔레그램 창을 눌러 본다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v110_ui.py

확인 항목
  · 입력 탭에서 [로컬 파일]을 고르면 **[📁 파일 찾기]** 가 보이고, 누르면 고른 경로가 칸에 들어감
  · **[📁 파일 찾기(여러 개)]** → 채널 체크박스 → **[선택 채널에 일괄 적용]** 이 실제로
    CH1~CH3 소스를 바꾸는지(성공 건수 표시 포함)
  · 데모 바의 CH8 칩 → 1초 뒤 타일 장애 + 데모 메시지, 계통도 네모칸 장애·중앙 에러,
    하단 배너에 [시험] 판정, 텔레그램 창의 [보낸 알람]에 [시험] 기록
  · [🔄] 로 복구하면 타일이 정상으로 돌아오는지
  · 텔레그램 설정의 4단계 안내와 [🔍 토큰으로 자동 연결](가짜 텔레그램 서버) → chat_id 자동 입력
  · [💬 텔레그램 창]의 보낸 알람·받은 메시지 표시, [테스트 알람 보내기]
  · 원격 화면(?view=remote)에서는 데모 조작 버튼이 숨는지
  · 페이지 오류(자바스크립트 예외) 0건

파일 선택 창은 이 환경에 화면이 없어 실제 OS 대화상자를 띄울 수 없다 — 서버의 선택기를
가짜 함수로 바꿔 **화면 흐름**(버튼 → 응답 → 경로 채우기 → 적용)만 검증한다.
스크린샷은 /workspace/downloads/v110_*.png 로 남긴다.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/workspace/downloads")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v110"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v110_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor.config import SAMPLES_DIR, Config  # noqa: E402
from sdi_monitor.server import create_app  # noqa: E402

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, bool(ok), detail))
    print(("  OK  " if ok else " FAIL ") + name + (f"  [{detail}]" if detail else ""))


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"


class FakeTelegram(BaseHTTPRequestHandler):
    """실제 텔레그램 대신 getMe·getUpdates만 흉내 낸다(화면 흐름 검증용)."""

    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        return self._json({"ok": True, "result": {"message_id": 9}})

    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0].endswith("/getMe"):
            return self._json({"ok": True, "result": {
                "id": 1, "first_name": "SDI", "last_name": "알림봇", "username": "sdi_alarm_bot"}})
        if self.path.split("?")[0].endswith("/getUpdates"):
            return self._json({"ok": True, "result": [
                {"update_id": 1, "message": {
                    "message_id": 5, "date": int(time.time()),
                    "text": "/start", "chat": {"id": 777, "type": "private", "first_name": "장부장"},
                    "from": {"first_name": "장부장", "username": "jang"}}}]})
        return self._json({"ok": False, "description": "unknown"})

    def log_message(self, *args):
        pass


tg_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
threading.Thread(target=tg_srv.serve_forever, daemon=True).start()
TG_BASE = f"http://127.0.0.1:{tg_srv.server_address[1]}"

picked: list[list[str]] = []


def fake_pick(multiple=True, title="", directory="", kinds=None):
    """화면이 부르는 파일 선택기 — OS 창 대신 정해 둔 파일을 돌려준다."""
    paths = [str(SAMPLES_DIR / "ch2.mp4")] if not multiple else \
        [str(SAMPLES_DIR / f"ch{i}.mp4") for i in (3, 4, 5)]
    picked.append(paths)
    return {"ok": True, "canceled": False, "paths": paths, "path": paths[0],
            "count": len(paths), "method": "fake(화면 시험)", "error": ""}


def wait_health(timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


def state() -> dict:
    with urllib.request.urlopen(BASE + "/api/state", timeout=5) as r:
        return json.loads(r.read().decode())


def wait_state(pred, timeout=15.0, interval=0.3):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = state()
        if pred(last):
            return last
        time.sleep(interval)
    return last


def main() -> int:
    cfg = Config()
    cfg.settings["telegram"].update({
        "mock": True, "enabled": True, "min_grade": 2, "send_photo": True, "send_video": True,
        "api_base": TG_BASE, "bot_token": "123:ABC", "chat_id": "", "bot_username": "",
    })
    app = create_app(cfg)
    app.state.pick_files = fake_pick

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1
    ok_state = wait_state(lambda s: all(c["status"] == "ok" for c in s["channels"]), timeout=45)
    check("8채널 정상 시작", all(c["status"] == "ok" for c in (ok_state or {}).get("channels", [])),
          str((ok_state or {}).get("summary")))

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2500)
            check("데모 바 표시", page.locator("#demo-strip").is_visible())
            check("텔레그램 버튼 표시", page.locator("#btn-telegram").is_visible())

            # ---------- 1) 입력 탭 — 파일 찾기 ----------
            page.click("#btn-settings")
            page.click("#open-input")
            page.wait_for_timeout(600)
            page.select_option('#panel-input select[data-in-kind="1"]', "file")
            page.wait_for_timeout(500)
            pick_btn = page.locator('#panel-input [data-in-pick="1"]')
            check("[로컬 파일] 고르면 [📁 파일 찾기] 보임", pick_btn.is_visible())
            pick_btn.click()
            page.wait_for_timeout(900)
            path_value = page.input_value('#panel-input input[data-in-path="1"]')
            check("찾기 결과가 경로 칸에 들어감", path_value.endswith("ch2.mp4"), path_value)
            check("가짜 선택기에 multiple=False로 요청", picked and picked[0][0].endswith("ch2.mp4"),
                  str(picked[:1]))
            page.screenshot(path=str(OUT / "v110_input_pick.png"))
            page.click('#panel-input [data-in-apply="1"]')
            page.wait_for_timeout(1500)
            ch1 = next(c for c in state()["channels"] if c["ch"] == 1)
            check("[적용]으로 CH1 소스 변경", ch1["source_full"].endswith("ch2.mp4"), ch1["source_full"])

            # ---------- 2) 일괄 선택·적용 ----------
            page.click("#in-pick-many")
            page.wait_for_timeout(900)
            for n in (1, 2, 3):
                page.check(f'#in-chk input[data-bulk-ch="{n}"]')
            page.select_option("#in-bulk-mode", "map")
            page.wait_for_timeout(200)
            check("고른 파일이 목록에 표시", "ch3.mp4" in page.inner_text("#in-pick-list"),
                  page.inner_text("#in-pick-list")[:80])
            page.click("#in-bulk-apply")
            page.wait_for_timeout(1800)
            msg = page.inner_text("#in-pick-msg")
            check("일괄 적용 결과 표시", "성공 3건" in msg, msg[:100])
            st = state()
            got = {c["ch"]: Path(c["source_full"]).name for c in st["channels"] if c["ch"] in (1, 2, 3)}
            check("CH1~CH3 순서대로 넣어짐",
                  got == {1: "ch3.mp4", 2: "ch4.mp4", 3: "ch5.mp4"}, str(got))
            page.screenshot(path=str(OUT / "v110_bulk_apply.png"))

            # ---------- 3) 데모 신호 끊김 ----------
            page.click("#drawer-close")
            page.wait_for_timeout(500)
            page.click('#demo-chips [data-demo="8"]')
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / "v110_demo_cut_instant.png"))
            st = wait_state(lambda s: next((c for c in s["channels"]
                                            if c["ch"] == 8 and c["status"] == "fault"), None), timeout=8)
            ch8 = next((c for c in st["channels"] if c["ch"] == 8), {})
            check("CH8 타일 장애(무신호)", ch8.get("status") == "fault"
                  and any(i["type"] == "nosignal" for i in ch8.get("issues", [])), str(ch8.get("issues")))
            check("타일 ⚡ → 🔄 로 바뀜", page.inner_text("#cell-8 .cell-demo").strip() == "🔄",
                  page.inner_text("#cell-8 .cell-demo"))
            check("데모 칩 강조", "on" in (page.get_attribute('#demo-chips [data-demo="8"]', "class") or ""),
                  page.get_attribute('#demo-chips [data-demo="8"]', "class"))
            page.wait_for_timeout(2500)
            banner = page.inner_text("#b-text")
            check("배너에 [시험] 판정", "[시험]" in banner and "MUX OUT" in banner, banner[:110])
            page.screenshot(path=str(OUT / "v110_demo_multiview.png"))

            # 계통도에서 같은 장애 확인
            page.click('#view-tabs [data-view="diagram"]')
            page.wait_for_timeout(1200)
            node_cls = page.get_attribute("#node-8", "class") or ""
            err_text = page.inner_text("#node-8 .node-err")
            check("계통도 CH8 장애 강조", "fault" in node_cls, node_cls)
            check("계통도 중앙 에러 표시", "무신호" in err_text, err_text)
            page.screenshot(path=str(OUT / "v110_demo_diagram.png"))

            # 텔레그램 창 — 데모로 나간 [시험] 알람 기록
            page.click("#btn-telegram")
            page.wait_for_selector("#tgwin:not([hidden])", timeout=10000)
            page.wait_for_timeout(1500)
            sent_text = page.inner_text("#tg-sent")
            msgs_text = page.inner_text("#tg-msgs")
            check("텔레그램 창 — 보낸 알람에 [시험]", "[시험]" in sent_text, sent_text[:90].replace("\n", " "))
            check("텔레그램 창 — 받은 메시지 표시", "/start" in msgs_text, msgs_text[:60])
            page.screenshot(path=str(OUT / "v110_telegram_window.png"))

            page.click("#tgwin-test")
            page.wait_for_timeout(1800)
            check("[테스트 알람 보내기] 응답", "보냈습니다" in page.inner_text("#tgwin-msg"),
                  page.inner_text("#tgwin-msg"))
            page.click("#tgwin-close")
            page.wait_for_timeout(400)

            # ---------- 4) 복구 ----------
            page.click('#view-tabs [data-view="multiview"]')
            page.wait_for_timeout(500)
            page.click('#demo-chips [data-demo="8"]')
            st = wait_state(lambda s: next((c for c in s["channels"]
                                            if c["ch"] == 8 and c["status"] == "ok"), None), timeout=10)
            ch8 = next((c for c in st["channels"] if c["ch"] == 8), {})
            check("복구 후 CH8 정상", ch8.get("status") == "ok", ch8.get("status"))
            page.wait_for_timeout(1800)          # 화면은 /ws/state 1초 주기로 따라온다
            check("데모 칩 해제", "on" not in (page.get_attribute('#demo-chips [data-demo="8"]', "class") or ""))
            check("타일 ⚡로 복귀", page.inner_text("#cell-8 .cell-demo").strip() == "⚡")

            # ---------- 5) 텔레그램 설정 4단계 + 자동 연결 ----------
            page.click("#btn-settings")
            page.wait_for_timeout(700)
            page.evaluate("() => { const b = document.querySelector('.drawer-body'); if (b) b.scrollTop = 0; }")
            page.wait_for_timeout(300)
            page.screenshot(path=str(OUT / "v110_telegram_guide.png"))
            guide = page.inner_text(".tg-guide")
            check("4단계 안내 표시", all(k in guide for k in ("@BotFather", "/newbot", "/start",
                                                              "토큰으로 자동 연결")), guide[:80])
            page.fill("#tg-token", "123:ABC")
            page.click("#tg-discover")
            page.wait_for_timeout(1800)
            chat_id = page.input_value("#tg-chat")
            check("자동 연결로 chat_id 채움", chat_id == "777", chat_id)
            check("연결 안내 표시", "연결" in page.inner_text("#tg-disc-msg"),
                  page.inner_text("#tg-disc-msg"))
            check("봇 아이디 저장·모드 표시", "sdi_alarm_bot" in page.inner_text(".tg-guide")
                  or "sdi_alarm_bot" in (page.content()), "t.me 링크")
            page.screenshot(path=str(OUT / "v110_telegram_settings.png"))

            # ---------- 6) 원격 화면 ----------
            page.goto(BASE + "/?view=remote", wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2000)
            check("원격에서는 데모 끊기 숨김", not page.locator("#demo-all").is_visible())
            check("원격에서도 텔레그램 창 버튼", page.locator("#btn-telegram").is_visible())
            page.screenshot(path=str(OUT / "v110_remote.png"))
            browser.close()
    finally:
        server.should_exit = True
        th.join(10)
        tg_srv.shutdown()

    check("자바스크립트 오류 0건", not errors, "; ".join(errors[:3]))
    bad = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} 통과")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
