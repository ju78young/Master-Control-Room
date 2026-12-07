"""v1.1.1 화면 검증 — 실제 Chromium으로 FFmpeg 안내·버전 표시·파일 선택 경고를 눌러 본다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v111_ui.py

확인 항목
  · 상단 버전 표시가 v1.1.1
  · 설정 → 입력에서 **지금 쓰는 FFmpeg**(출처·버전)가 보이고, SDI 보드용 DeckLink 안내가 함께 보임
  · [📁 파일 찾기]가 영상이 아닌 파일을 돌려주면 **경고 문구**가 화면에 표시됨
    (macOS는 확장자 필터 없이 창을 열므로 이 경고가 실제로 쓰인다)
  · 페이지 오류(자바스크립트 예외) 0건

실제 macOS 파일 대화상자와 실제 SDI 보드는 이 환경(Linux·화면 없음)에서 확인할 수 없어,
대화상자는 서버의 선택기를 가짜 함수로 바꿔 화면 흐름만 본다. FFmpeg가 실제로 실행되는지는
`--self-check`와 tests/test_v111.py가 실물 바이너리로 확인한다.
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
RUNTIME = ROOT / "runtime_uicheck_v111"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v111_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor.config import SAMPLES_DIR, Config, VERSION  # noqa: E402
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

# 영상이 아닌 파일을 고른 경우 — macOS에서 필터 없이 연 뒤의 상황을 흉내 낸다.
NOTE = RUNTIME / "메모.txt"
NOTE.parent.mkdir(parents=True, exist_ok=True)
NOTE.write_text("영상이 아닌 파일", encoding="utf-8")


def fake_pick(multiple=True, title="", directory="", kinds=None):
    path = str(NOTE if multiple else SAMPLES_DIR / "ch2.mp4")
    return {"ok": True, "canceled": False, "path": path, "paths": [path], "count": 1,
            "method": "fake(화면 시험)", "error": "",
            "warning": ("영상 확장자가 아닌 파일도 있습니다: 메모.txt — 그래도 그대로 넣었습니다"
                        "(열리지 않으면 다른 파일을 고르세요)") if multiple else ""}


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
    app = create_app(cfg)
    app.state.pick_files = fake_pick

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1

    with urllib.request.urlopen(BASE + "/api/system/ffmpeg", timeout=5) as r:
        ff = json.loads(r.read().decode())
    check("API — FFmpeg 출처·버전", bool(ff.get("path")) and bool(ff.get("version")),
          f"{ff.get('source')} · {str(ff.get('version'))[:40]}")

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2000)

            check("상단 버전 v1.1.1", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))

            page.click("#btn-settings")
            page.click("#open-input")
            page.wait_for_timeout(900)
            note = page.inner_text("#in-ffmpeg-note")
            check("FFmpeg 안내 — 출처 표시", "지금 쓰는 FFmpeg" in note, note[:110])
            check("FFmpeg 안내 — DeckLink 문구", "DeckLink" in note or "SDI 보드" in note, note[-60:])
            page.screenshot(path=str(OUT / "v111_input_ffmpeg.png"))

            # 영상이 아닌 파일 → 경고
            page.click("#in-pick-many")
            page.wait_for_timeout(1000)
            msg = page.inner_text("#in-pick-msg")
            check("영상 아닌 파일 경고 표시", "영상 확장자가 아닌" in msg, msg[:100])
            page.screenshot(path=str(OUT / "v111_pick_warning.png"))

            # 채널 하나로도 같은 경고
            page.select_option('#panel-input select[data-in-kind="1"]', "file")
            page.wait_for_timeout(400)
            page.click('#panel-input [data-in-pick="1"]')
            page.wait_for_timeout(900)
            m1 = page.inner_text("#in-msg-1")
            check("채널 선택 경고 표시", "영상 확장자가 아닌" in m1 or "파일:" in m1, m1[:80])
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
