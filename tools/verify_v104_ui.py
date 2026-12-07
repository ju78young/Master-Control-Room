"""v1.0.4 화면 검증 — 실제 Chromium으로 서버에 접속해 업데이트 UI를 직접 눌러 확인한다.

    python tools/verify_v104_ui.py

서버(임시 runtime)를 띄우고, Playwright로
  · 헤더의 현재 버전 표시와 [업데이트 확인] 버튼
  · 업데이트 창: 현재/최신 버전, 릴리즈 노트, 내려받기 버튼
  · 맥 첫 실행 안내(명령·복사 버튼·윈도우 안내)
  · /api/update/check 응답을 가짜 릴리즈로 바꿔 새 버전 표시까지
를 확인하고 downloads/에 스크린샷을 남긴다. (실제 GitHub 조회는 하지 않는다 — 네트워크와
무관하게 화면을 검증하려고 응답을 가로챈다. 실제 조회는 pytest의 updater 시험이 맡는다.)
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/workspace/downloads")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v104"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("LD_LIBRARY_PATH",
                      "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")

sys.path.insert(0, str(ROOT))

from sdi_monitor.config import VERSION  # noqa: E402

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, bool(ok), detail))
    print(("  OK  " if ok else " FAIL ") + name + (f"  [{detail}]" if detail else ""))


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode())


def wait_health(timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if api("/api/health").get("ok"):
                return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


LATEST = "9.9.9"          # 가짜 “새 버전” — 판이 올라가도 이 시험이 계속 유효하려고 고정

FAKE_CHECK = {
    "ok": True, "current": VERSION, "latest": LATEST, "has_update": True,
    "tag": "v" + LATEST, "name": "SDI Monitor v" + LATEST, "published": "2026-12-10T01:00:00Z",
    "page": "https://github.com/ju78young/Master-Control-Room/releases/tag/v" + LATEST,
    "notes": ("# SDI 주조정실 출력 감시 v" + LATEST + "\n\n"
              "- 업데이트 확인이 더 빨라졌습니다.\n"
              "- 맥에서 dmg 교체 뒤 서명을 다시 합니다.\n"
              "- 무신호 판정 유예 시간을 조정했습니다."),
    "asset": {"name": "SDI_Monitor-v" + LATEST + "-macos-arm64.dmg", "url": "https://example/x.dmg",
              "size": 100960160, "sha256": "b" * 64, "kind": "dmg"},
    "assets": [], "install_kind": "bundle", "platform": "macos",
    "checked_at": "2026-12-06 14:40:00", "error": "",
}


def main() -> int:
    from playwright.sync_api import sync_playwright

    shutil.rmtree(RUNTIME, ignore_errors=True)
    log = open(RUNTIME.parent / "_uicheck_v104_server.log", "wb")
    srv = subprocess.Popen([sys.executable, "-m", "sdi_monitor", "--port", str(PORT),
                            "--no-browser"], cwd=str(ROOT), stdout=log, stderr=log)
    try:
        if not wait_health():
            print("서버가 뜨지 않았습니다 — 로그:")
            print((RUNTIME.parent / "_uicheck_v104_server.log").read_text(errors="ignore")[-2000:])
            return 1
        end = time.time() + 25
        while time.time() < end:
            st = api("/api/state")
            if all(c["input_state"]["text"] == "수신 중" for c in st["channels"]):
                break
            time.sleep(0.5)
        print("서버 준비 완료:", BASE)

        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900},
                                    device_scale_factor=1)
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/api/update/check*", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(FAKE_CHECK)))
            page.goto(BASE + "/", wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=20000)
            time.sleep(3.0)

            # ---- 헤더: 버전 표시 · 업데이트 확인 버튼
            check("헤더에 현재 버전 표시",
                  page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))
            check("헤더에 [업데이트 확인] 버튼",
                  page.is_visible("#btn-update")
                  and "업데이트 확인" in page.inner_text("#btn-update"))
            page.screenshot(path=str(OUT / "v104_multiview.png"))

            # ---- 업데이트 창
            page.click("#btn-update")
            page.wait_for_selector("#upd", state="visible")
            page.wait_for_function(
                f"() => (document.querySelector('#upd-latest')?.textContent || '').includes('{LATEST}')",
                timeout=10000)
            check("업데이트 창이 열림", page.is_visible("#upd"))
            check("현재 버전 표시", page.inner_text("#upd-cur").strip() == f"v{VERSION}",
                  page.inner_text("#upd-cur"))
            check("최신 버전 표시", page.inner_text("#upd-latest").strip() == f"v{LATEST}")
            check("새 버전 안내 문구", f"새 버전 v{LATEST}" in page.inner_text("#upd-state"),
                  page.inner_text("#upd-state"))
            check("릴리즈 노트 표시", page.is_visible("#upd-notes")
                  and "업데이트 확인이 더 빨라졌습니다" in page.inner_text("#upd-notes"))
            check("내려받기 버튼 표시", page.is_visible("#upd-download"))
            check("적용 버튼은 받기 전 숨김", not page.is_visible("#upd-apply"))
            page.screenshot(path=str(OUT / "v104_update_panel.png"))

            # ---- 맥 첫 실행 안내
            page.click("#upd-help-mac summary")
            time.sleep(0.4)
            help_text = page.inner_text("#upd-help-mac")
            check("맥 안내 펼침", "손상되었기 때문에" in help_text)
            check("맥 안내에 xattr·codesign 명령",
                  'xattr -cr "/Applications/SDI Monitor.app"' in help_text
                  and 'codesign --force --deep --sign -' in help_text)
            check("명령 복사 버튼", page.is_visible("#upd-copy"))
            page.screenshot(path=str(OUT / "v104_update_macguide.png"))
            page.click("#upd-help-mac summary")

            # ---- 윈도우 안내
            page.click("#upd > .upd-box > .upd-body > details:nth-of-type(2) summary")
            time.sleep(0.3)
            win_text = page.inner_text("#upd > .upd-box > .upd-body > details:nth-of-type(2)")
            check("윈도우 안내(설치형·포터블·UAC)", "사용자 계정 컨트롤" in win_text
                  and "SDI_Monitor_Data" in win_text)

            # ---- 내려받기 진행률 → 완료 → 적용 (응답을 가로채 화면 동작만 본다)
            page.route("**/api/update/download*", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"ok": True, "state": "downloading"})))
            state = {"n": 0}

            def status_route(route):
                state["n"] += 1
                if state["n"] <= 2:
                    body = {"state": "downloading", "progress": 42.0, "received": 42_000_000,
                            "total": 100_991_533, "received_text": "40.1MB", "total_text": "96.3MB",
                            "message": "내려받는 중 — SDI_Monitor-v1.0.5-macos-arm64.dmg",
                            "error": "", "verified": "", "context": {"kind": "bundle", "supported": True}}
                else:
                    body = {"state": "ready", "progress": 100.0, "received": 100_991_533,
                            "total": 100_991_533, "received_text": "96.3MB", "total_text": "96.3MB",
                            "message": "내려받기 완료 — SHA-256 확인 (릴리즈 해시). [적용하고 재시작]을 누르세요.",
                            "error": "", "verified": "SHA-256 확인 (릴리즈 해시)",
                            "context": {"kind": "bundle", "supported": True}}
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

            page.route("**/api/update/status*", status_route)
            page.route("**/api/update/apply*", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"ok": True, "state": "applying",
                                 "message": "잠시 뒤 앱이 닫히고 새 버전으로 다시 열립니다."})))
            page.on("dialog", lambda d: d.accept())

            page.click("#upd-download")
            page.wait_for_function(
                "() => (document.querySelector('#upd-pct')?.textContent || '').includes('42')",
                timeout=8000)
            check("내려받기 진행률 표시", "42%" in page.inner_text("#upd-pct")
                  and "40.1MB/96.3MB" in page.inner_text("#upd-pct"), page.inner_text("#upd-pct"))

            page.wait_for_function(
                "() => document.querySelector('#upd-apply') && !document.querySelector('#upd-apply').hidden",
                timeout=8000)
            check("내려받기 완료 → 적용 버튼 표시", page.is_visible("#upd-apply"))
            check("완료 상태 문구(진행률 100%)", "100%" in page.inner_text("#upd-pct")
                  and "SHA-256 확인" in page.inner_text("#upd-pct"), page.inner_text("#upd-pct"))
            page.screenshot(path=str(OUT / "v104_update_ready.png"))

            page.click("#upd-apply")
            page.wait_for_function(
                "() => (document.querySelector('#upd-state')?.textContent || '').includes('다시 열립니다')",
                timeout=8000)
            check("적용 누르면 재시작 안내", "다시 열립니다" in page.inner_text("#upd-state"),
                  page.inner_text("#upd-state"))

            check("스크립트 오류 없음", not errors, "; ".join(errors)[:200])
            browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=8)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait(timeout=5)
        log.close()

    bad = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} 확인 통과")
    for name, ok, detail in bad:
        print("  실패:", name, detail)
    print("스크린샷:", ", ".join(str(p) for p in sorted(OUT.glob("v104_*.png"))))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
