"""v1.2.1 화면 시험 — Tailscale 외부 접속 QR 자동 표시.

실제 서버를 띄우고 Chromium으로 설정 화면을 열어 확인한다.
  · Tailscale 꺼짐: QR 이미지 없이 "Tailscale 꺼짐" 안내
  · Tailscale 켜짐(감지 결과만 가짜로 주입): 고정 주소 QR 이미지 표시
  · 인접 버튼(주소 저장·오늘 일일 리포트·입력 구성) 클릭이 살아 있음
  · 기존 사내망 QR·텔레그램 QR 유지, JS 오류 0건

스크린샷: downloads/v121_settings_ts_off.png, v121_settings_ts_on.png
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
OUT = ROOT / "downloads"
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v121"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v121_home"))
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor import server as srvmod  # noqa: E402
from sdi_monitor.config import VERSION, Config  # noqa: E402
from sdi_monitor.server import create_app  # noqa: E402

checks: list[tuple[str, bool, str]] = []
TS_ON = {"on": False}   # 감지 결과 주입 스위치 (실제 Tailscale 없이 켜짐 상태 재현)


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


def wait_health(timeout: float = 60.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


def ts_state(page) -> dict:
    return page.evaluate("""() => {
      const img = document.querySelector('#tsqr-img');
      const url = document.querySelector('#ts-url');
      const note = document.querySelector('#ts-note');
      const lan = document.querySelector('#qr-img');
      const bot = document.querySelector('#botqr-img');
      return {
        imgDisplay: img ? img.style.display : 'missing',
        imgLoaded: img ? (img.complete && img.naturalWidth > 0) : false,
        url: url ? url.textContent : '',
        note: note ? note.textContent : '',
        lanLoaded: lan ? (lan.complete && lan.naturalWidth > 0) : false,
        botLoaded: bot ? (bot.complete && bot.naturalWidth > 0) : false,
      };
    }""")


def main() -> int:
    # 감지만 가짜로 — QR 생성·API·화면은 실제 코드 그대로 돈다.
    srvmod.tailscale_ip = lambda: "100.99.88.77" if TS_ON["on"] else None
    srvmod.tailscale_url = lambda port: (f"http://100.99.88.77:{port}"
                                         if TS_ON["on"] else None)
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    if not wait_health():
        print("서버가 뜨지 않음")
        return 1
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            exe = os.environ.get("SDI_CHROMIUM") or None
            if not exe:   # 설치된 Chromium이 playwright 기본 경로와 다르면 찾아 쓴다
                import glob
                cands = sorted(glob.glob(str(Path.home() / ".cache/ms-playwright"
                                             / "chromium-*" / "chrome-linux64" / "chrome")))
                exe = cands[-1] if cands else None
            browser = p.chromium.launch(executable_path=exe, args=["--no-sandbox",
                                              "--autoplay-policy=no-user-gesture-required"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#btn-settings", timeout=60000)
            page.wait_for_timeout(3000)
            ver = page.inner_text("#app-ver")
            check("상단 버전 v1.2.1", ver.strip() == "v1.2.1", ver)

            # ---- 1) Tailscale 꺼짐
            page.click("#btn-settings")
            page.wait_for_selector("#ts-qrbox", timeout=30000)
            page.wait_for_timeout(2000)
            st = ts_state(page)
            check("꺼짐: QR 이미지 숨김", st["imgDisplay"] == "none", str(st))
            check("꺼짐: 'Tailscale 꺼짐' 안내", "Tailscale 꺼짐" in st["url"], st["url"])
            check("기존 사내망 QR 유지", st["lanLoaded"])
            check("기존 텔레그램 QR 유지", st["botLoaded"])
            page.locator("#ts-qrbox").scroll_into_view_if_needed()
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / "v121_settings_ts_off.png"))

            # ---- 2) Tailscale 켜짐 (설정 다시 열기)
            TS_ON["on"] = True
            page.click("#btn-settings")   # 닫기
            page.wait_for_timeout(800)
            page.click("#btn-settings")   # 다시 열기 — 새로 감지한다
            page.wait_for_selector("#ts-qrbox", timeout=30000)
            page.wait_for_timeout(2500)
            st = ts_state(page)
            check("켜짐: QR 이미지 표시·로드", st["imgDisplay"] != "none" and st["imgLoaded"],
                  str(st))
            check("켜짐: 고정 주소 표시", st["url"].startswith("http://100.99.88.77:"),
                  st["url"])
            check("켜짐: 안내 문구", "Tailscale 켜짐" in st["note"], st["note"][:50])
            page.locator("#ts-qrbox").scroll_into_view_if_needed()
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / "v121_settings_ts_on.png"))

            # ---- 3) 인접 버튼 클릭 (주소 저장 · 운영 버튼)
            page.locator("#web-url-save").scroll_into_view_if_needed()
            page.fill("#web-internal-url", "http://192.168.1.50:8080")
            page.click("#web-url-save")
            page.wait_for_timeout(3000)
            # 저장 성공하면 설정 화면을 다시 그린다 — 입력칸에 저장값이 남아 있으면 동작한 것
            saved = page.evaluate("() => document.querySelector('#web-internal-url')?.value")
            check("인접 [주소 저장] 버튼 동작", saved == "http://192.168.1.50:8080", str(saved))
            for sel, name in (("#open-report", "오늘 일일 리포트"),
                              ("#open-input", "입력 구성(DeckLink)")):
                page.locator(sel).scroll_into_view_if_needed()
                box = page.locator(sel).bounding_box()
                check(f"인접 [{name}] 버튼 보임·클릭 가능",
                      bool(box) and box["width"] > 30, str(box))
            page.click("#open-input")
            page.wait_for_timeout(2000)
            body = page.inner_text("body")
            check("[입력 구성] 클릭 후 화면 전환", "DeckLink" in body or "입력" in body)
            check("페이지 자바스크립트 오류 0건", not errors, "; ".join(errors[:3]))
            browser.close()
    finally:
        try:
            server.should_exit = True
        except Exception:
            pass
    bad = [c for c in checks if not c[1]]
    print()
    print(f"결과: {len(checks) - len(bad)}/{len(checks)} 통과")
    for name, _ok, detail in bad:
        print("  실패:", name, detail)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
