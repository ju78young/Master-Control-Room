"""v1.0.5 화면 검증 — 실제 Chromium으로 서버에 접속해 새 화면을 직접 눌러 확인한다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v105_ui.py

확인 항목
  · 멀티뷰어 8채널 + 보조 소스(CH9) 추가 후 타일·계통도 반영
  · 계통도: 칸 안 영상+좌우 세로 L/R 미터, 칸 위 이름, 칸 아래 상태, 장애일 때만 중앙 에러 배지
  · 타일 클릭 → 확대 모달, [소리 켜기]로 /ws/audio PCM이 실제로 오는지, 볼륨 슬라이더
  · 설정: 저장 폴더 표시·변경·폴더 열기 버튼
  · 페이지 오류(자바스크립트 예외) 0건
스크린샷은 /workspace/downloads/v105_*.png 로 남긴다.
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
RUNTIME = ROOT / "runtime_uicheck_v105"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v105_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

import uvicorn  # noqa: E402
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


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode())


def wait_health(timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            return api("/api/health")["ok"]
        except Exception:
            time.sleep(0.3)
    return False


def main() -> int:
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1
    time.sleep(7)                      # 샘플 디코딩·첫 프레임

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox",
                                              "--autoplay-policy=no-user-gesture-required"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(4000)

            # 1) 멀티뷰어
            page.screenshot(path=str(OUT / "v105_multiview.png"))
            cells = page.eval_on_selector_all("#multiview .cell", "els => els.length")
            check("멀티뷰어 8채널 타일", cells == 8, str(cells))
            check("타일에 L/R 미터", page.eval_on_selector_all("#cell-1 .vu-fill", "e => e.length") == 2)

            # 2) 보조 소스 추가 → 타일·계통도 반영
            r = page.evaluate("""async () => {
                const res = await fetch('/api/channels/extras', {method: 'POST',
                  headers: {'Content-Type': 'application/json'},
                  body: JSON.stringify({kind: 'file', title: '현장 카메라', path: '%s'})});
                return {status: res.status, body: await res.json()};
            }""" % str(SAMPLES_DIR / "ch1.mp4").replace("\\", "\\\\"))
            check("보조 소스 추가 API", r["status"] == 200 and r["body"].get("ch") == 9, str(r)[:160])
            page.reload(wait_until="load")
            page.wait_for_selector("#cell-9 canvas", timeout=20000)
            page.wait_for_timeout(3500)
            check("CH9 타일 표시", page.eval_on_selector_all("#multiview .cell", "e => e.length") == 9)
            check("CH9 타일 삭제 버튼", page.is_visible("#cell-9 .cell-del"))
            page.screenshot(path=str(OUT / "v105_extras.png"))

            # 3) 계통도 — 정상일 때 중앙 에러 배지 없음
            page.click('#view-tabs .tab[data-view="diagram"]')
            page.wait_for_timeout(1200)
            check("계통도 노드 9개", page.eval_on_selector_all("#diagram .node", "e => e.length") == 9)
            check("세로 미터(칸 안)", page.eval_on_selector_all("#node-1 .node-box .vm", "e => e.length") == 2)
            check("칸 위 이름", "SBS NET main" in page.inner_text("#node-1 .node-top"))
            check("칸 아래 상태", "정상" in page.inner_text("#node-1 .node-bot"))
            check("정상일 때 에러 배지 숨김", not page.is_visible("#node-1 .node-err"))
            check("계통선(화살표) 그려짐", page.eval_on_selector_all("#links path", "e => e.length") > 0)
            # CH8 프리즈 주입 → 중앙 에러 배지
            urllib.request.urlopen(urllib.request.Request(
                f"{BASE}/api/channels/8/fault",
                data=json.dumps({"kind": "freeze", "on": True}).encode(),
                headers={"Content-Type": "application/json"}), timeout=5)
            page.wait_for_timeout(5000)
            check("장애 시 중앙 에러 배지", page.is_visible("#node-8 .node-err"),
                  page.inner_text("#node-8 .node-err"))
            page.screenshot(path=str(OUT / "v105_diagram.png"))
            urllib.request.urlopen(urllib.request.Request(f"{BASE}/api/faults/clear",
                                                          data=b"{}", method="POST",
                                                          headers={"Content-Type": "application/json"}),
                                   timeout=5)

            # 4) 확대 + 실시간 오디오
            page.click('#view-tabs .tab[data-view="multiview"]')
            page.wait_for_timeout(600)
            page.click("#cell-6 canvas")
            page.wait_for_selector("#modal", state="visible")
            page.wait_for_timeout(1500)
            check("확대 모달 열림", page.is_visible("#zoom-canvas"))
            check("볼륨 슬라이더", page.is_visible("#audio-vol"))
            page.click("#audio-toggle")
            page.wait_for_function("() => (window.__sdiAudioState?.().bytes || 0) > 20000",
                                   timeout=15000)
            st = page.evaluate("() => window.__sdiAudioState()")
            check("실시간 오디오 PCM 수신", st["bytes"] > 20000, f"{st}")
            check("AudioContext 동작", st["ctx"] == "running", st["ctx"])
            page.eval_on_selector(
                "#audio-vol", "el => { el.value = 45; el.dispatchEvent(new Event('input')); }")
            check("볼륨 표시 갱신", page.inner_text("#audio-vol-tx") == "45%")
            page.wait_for_timeout(1200)
            page.screenshot(path=str(OUT / "v105_zoom_audio.png"))
            page.click("#audio-toggle")          # 소리 끄기
            page.wait_for_timeout(400)
            check("소리 끄면 구독 해제", page.evaluate("() => window.__sdiAudioState().on") is False)
            page.click("#modal-close")

            # 5) 설정 — 저장 폴더
            page.click("#btn-settings")
            page.wait_for_selector("#panel-settings #st-path", state="visible")
            cur = page.input_value("#st-path")
            check("저장 폴더 표시", str(RUNTIME) in cur, cur)
            check("폴더 열기 버튼", page.is_visible("#st-open"))
            newdir = str(ROOT / "runtime_uicheck_v105_new")
            page.fill("#st-path", newdir)
            page.click("#st-save")
            page.wait_for_function(
                "p => (document.querySelector('#st-now')?.textContent || '').includes(p)",
                arg=newdir, timeout=15000)
            got = api("/api/storage")["current"]
            check("저장 폴더 변경", got.startswith(newdir), got)
            # 설정 패널을 텔레그램 위쪽(저장 폴더)까지 스크롤해 캡처
            page.eval_on_selector("#panel-settings", "el => el.scrollTop = el.scrollHeight")
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / "v105_settings.png"))
            page.click("#drawer-close")

            # 6) 보조 소스 삭제 (화면 동작)
            page.on("dialog", lambda d: d.accept())
            page.click("#cell-9 .cell-del")
            page.wait_for_timeout(1200)
            check("CH9 삭제 후 8채널", page.eval_on_selector_all("#multiview .cell", "e => e.length") == 8)

            browser.close()
    finally:
        server.should_exit = True
        th.join(10)

    check("자바스크립트 오류 없음", not errors, " | ".join(errors[:3]))
    ok = all(c[1] for c in checks)
    print("\n" + ("모두 통과" if ok else "실패 있음") + f" — {sum(1 for c in checks if c[1])}/{len(checks)}")
    print("스크린샷:", ", ".join(sorted(p.name for p in OUT.glob("v105_*.png"))))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
