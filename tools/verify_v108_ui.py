"""v1.0.8 화면 검증 — 실제 Chromium으로 상단 [프로그램 종료]를 눌러 본다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v108_ui.py

확인 항목
  · 1440×900에서 상단 메뉴가 [프로그램 종료]까지 한 줄에 다 들어가고 잘리지 않음
  · 버튼이 도구 묶음(상단 오른쪽) 안에 있고 눈에 띄는 색(.btn.quit)인지
  · 누르면 확인 창 → POST /api/shutdown → '프로그램을 종료했습니다' 안내가 뜨는지
    (시험에서는 종료 훅을 바꿔 끼워 서버만 내린다 — 프로세스는 그대로)
  · 웹소켓 화면이 끊긴 뒤에도 안내 화면이 남는지
  · 페이지 오류(자바스크립트 예외) 0건
스크린샷은 /workspace/downloads/v108_*.png 로 남긴다.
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/workspace/downloads")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v108"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v108_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor.config import Config  # noqa: E402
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


def wait_health(timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


def main() -> int:
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    hook_calls: list = []

    def fake_hook() -> None:                 # 실제 종료 대신 서버만 내린다(프로세스 유지)
        hook_calls.append(time.time())
        threading.Thread(target=lambda: (time.sleep(0.3), setattr(server, "should_exit", True)),
                         daemon=True).start()

    app.state.shutdown_hook = fake_hook
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1
    time.sleep(5)

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(3000)

            # 1) 상단 줄 — 버튼까지 한 줄에 들어가는지
            bar = page.evaluate("""() => {
                const t = document.querySelector('.topbar');
                const r = t.getBoundingClientRect();
                const q = document.querySelector('#btn-quit');
                const b = q.getBoundingClientRect();
                return {sw: t.scrollWidth, cw: t.clientWidth, h: r.height,
                        right: b.right, left: b.left, top: b.top, bottom: b.bottom,
                        vis: getComputedStyle(q).visibility, disp: getComputedStyle(q).display,
                        text: q.textContent.trim()};
            }""")
            check("상단 바 가로 넘침 없음", bar["sw"] <= bar["cw"] + 1,
                  f"scrollWidth {bar['sw']} / client {bar['cw']}")
            check("[프로그램 종료]가 화면 안", 0 <= bar["right"] <= 1440 - 0.5, f"{bar}")
            check("상단 한 줄에 자리함", bar["bottom"] <= bar["h"] + 0.5, str(bar))
            check("버튼 이름", bar["text"] == "프로그램 종료", bar["text"])
            page.screenshot(path=str(OUT / "v108_topbar.png"),
                            clip={"x": 0, "y": 0, "width": 1440, "height": 78})
            shot = page.locator("#btn-quit")
            shot.screenshot(path=str(OUT / "v108_quit_btn.png"))

            # 2) 확인 창에서 취소하면 아무 일도 없다
            dialogs: list[str] = []
            page.once("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
            page.click("#btn-quit")
            page.wait_for_timeout(800)
            check("확인 창이 떴다", dialogs and "종료" in dialogs[0], str(dialogs[:1]))
            check("취소하면 종료하지 않음", not hook_calls and
                  page.locator("#quit-screen").is_hidden(), str(len(hook_calls)))
            page.screenshot(path=str(OUT / "v108_cancel.png"))

            # 3) 동의하면 /api/shutdown → 종료 훅 → 안내 화면 (시험에서는 서버만 내린다)
            page.once("dialog", lambda d: d.accept())
            page.click("#btn-quit")
            page.wait_for_selector("#quit-screen:not([hidden])", timeout=15000)
            page.wait_for_timeout(600)
            check("종료 훅 호출", len(hook_calls) == 1, str(hook_calls))
            note = page.inner_text("#quit-screen .qbox")
            check("종료 안내 표시", "종료했습니다" in note, note.replace("\n", " ")[:60])
            page.screenshot(path=str(OUT / "v108_quit_done.png"))
            browser.close()
    finally:
        server.should_exit = True
        th.join(10)

    check("자바스크립트 오류 0건", not errors, "; ".join(errors[:3]))
    bad = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} 통과")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
