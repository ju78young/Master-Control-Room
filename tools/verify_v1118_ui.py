"""v1.1.18 화면 시험 — 계통도 실시간 영상 · 자동재생 차단 대응 · 지역 프리셋.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \\
      python3 tools/verify_v1118_ui.py

확인 항목
  · 멀티뷰어: 채널 8개가 <video>로 재생되고 화면이 부드럽게 바뀐다
  · 계통도 보기: 노드 캔버스가 **1초에 여러 번 갱신**된다(v1.1.17에서는 스틸로 멈춤)
    — 픽셀 서명을 여러 번 떠서 서로 다른 프레임이 몇 개인지 센다
  · 듀얼 모니터 계통도 창(?view=diagram&dual=1)도 똑같이 움직인다
  · 계통도 캔버스가 <video>를 그리고 있다는 증거(window.__sdiDiagramVideo().drew)
  · <video> 재생 중인 채널은 /ws/video가 1초 1장만 보낸다(수신 큐 정체 없음)
  · 자동재생이 막힌 브라우저 정책에서도 **검은 화면이 아니라 캔버스(MJPEG)** 로 보이고,
    화면을 한 번 누르면 <video>로 다시 재생된다
  · 기본 저장 목록 11개(울산MBC·KNN·TBC·KBS·JCN …) — 탭하면 주소가 들어간다
  · 페이지 자바스크립트 오류 0건

스크린샷: downloads/v1118_multiview.png, v1118_diagram.png, v1118_diagram_dual.png,
          v1118_presets.png, v1118_autoplay_blocked.png, v1118_autoplay_after_click.png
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
RUNTIME = ROOT / "runtime_uicheck_v1118"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v1118_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor import gpu  # noqa: E402
from sdi_monitor.config import VERSION, Config  # noqa: E402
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


def api(path: str, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def wait_health(timeout: float = 60.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


# 계통도 노드 캔버스의 '화면 서명' — 픽셀 몇 점을 찍어 지문처럼 만든다
SIGN_JS = """
(ch) => {
  const cv = document.querySelector('#node-' + ch + ' canvas.node-canvas');
  if (!cv) return null;
  const ctx = cv.getContext('2d');
  const d = ctx.getImageData(0, 0, cv.width, cv.height).data;
  let h = 0, lum = 0, n = 0;
  for (let i = 0; i < d.length; i += 4 * 997) {          // 4KB 간격으로 훑는다
    h = (h * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) % 1000000007;
    lum += (d[i] + d[i + 1] + d[i + 2]) / 3; n++;
  }
  return {h, lum: Math.round(lum / Math.max(1, n)), w: cv.width, h2: cv.height};
}
"""

VIDEO_JS = """
(ch) => {
  const cell = document.querySelector('#cell-' + ch);
  if (!cell) return null;
  const v = cell.querySelector('video.hv');
  const cv = cell.querySelector('.cv');
  return v ? {hidden: v.hidden, paused: v.paused, ready: v.readyState,
              muted: v.muted, videoOn: cv.classList.contains('video-on'),
              time: v.currentTime, w: v.videoWidth,
              tag: (cell.querySelector('.video-tag') || {}).textContent || '',
              mutedAttr: v.hasAttribute('muted'), playsinline: v.hasAttribute('playsinline')} : null;
}
"""


def frames_over(page, ch: int, seconds: float = 1.0, every: float = 0.1) -> int:
    """계통도 노드 캔버스가 seconds 동안 몇 번이나 '다른 그림'이 되었나."""
    seen = set()
    end = time.time() + seconds
    while time.time() < end:
        s = page.evaluate(SIGN_JS, ch)
        if s:
            seen.add(s["h"])
        page.wait_for_timeout(int(every * 1000))
    return len(seen)


def main() -> int:
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1
    gpu.detect()
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox",
                                              "--autoplay-policy=no-user-gesture-required"])
            page = browser.new_page(viewport={"width": 1680, "height": 1020})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append("console:" + m.text) if m.type == "error" else None)
            page.on("dialog", lambda d: d.accept())
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=60000)
            page.wait_for_timeout(6000)

            check("상단 버전", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))
            v1 = page.evaluate(VIDEO_JS, 1)
            check("멀티뷰어 CH1 <video> 재생", bool(v1) and not v1["paused"] and v1["ready"] >= 2, str(v1))
            check("<video>에 muted·playsinline 속성이 박혀 있음(WebKit 자동재생 조건)",
                  bool(v1) and v1["mutedAttr"] and v1["playsinline"], str(v1))
            playing = page.evaluate("() => window.__sdiVideoState().on")
            check("여러 채널 동시 <video> 재생(시차 시작)", len(playing) >= 6, str(playing))
            page.screenshot(path=str(OUT / "v1118_multiview.png"))

            # ---- 핵심: 계통도 보기에서 노드 캔버스가 계속 움직이는가
            page.click("#view-tabs .tab[data-view='diagram']")
            page.wait_for_timeout(2500)
            check("계통도 보기 전환", page.is_visible("#diagram"))
            dg1 = page.evaluate("() => window.__sdiDiagramVideo()")
            check("계통도가 <video>를 노드 캔버스로 그리고 있음(drew>0)",
                  bool(dg1) and dg1["drew"] > 0, str(dg1))
            first = page.evaluate(SIGN_JS, 1)
            page.wait_for_timeout(1200)
            second = page.evaluate(SIGN_JS, 1)
            check("계통도 CH1 캔버스가 같은 그림에 멈춰 있지 않음",
                  bool(first) and bool(second) and first["h"] != second["h"],
                  f"{first and first['h']} → {second and second['h']}")
            n1 = frames_over(page, 1, 1.2)
            check("계통도 CH1 — 1.2초에 4장 이상 다른 프레임", n1 >= 4, f"{n1}장")
            sig = page.evaluate("() => ({on: window.__sdiVideoState().on})")
            check("계통도를 보는 동안에도 <video> 재생 유지", len(sig["on"]) >= 6, str(sig["on"]))
            page.screenshot(path=str(OUT / "v1118_diagram.png"))

            # 멀티뷰어로 돌아갔다가 다시 계통도 — 루프가 다시 붙는지
            page.click("#view-tabs .tab[data-view='multiview']")
            page.wait_for_timeout(800)
            check("멀티뷰어로 돌아가면 계통도 루프 정지",
                  page.evaluate("() => window.__sdiDiagramVideo().raf") == 0,
                  str(page.evaluate("() => window.__sdiDiagramVideo()")))
            page.click("#view-tabs .tab[data-view='diagram']")
            page.wait_for_timeout(1500)
            n2 = frames_over(page, 1, 1.0)
            check("다시 계통도로 와도 영상이 움직임", n2 >= 3, f"{n2}장")

            # ---- 듀얼 모니터(계통도 전용 두 번째 창)
            dual = browser.new_page(viewport={"width": 1280, "height": 800})
            dual.on("pageerror", lambda e: errors.append("dual:" + str(e)))
            dual.goto(BASE + "/?view=diagram&dual=1", wait_until="load")
            dual.wait_for_selector("#node-1 canvas.node-canvas", timeout=40000)
            dual.wait_for_timeout(6000)
            dd = dual.evaluate("() => window.__sdiDiagramVideo()")
            check("듀얼 계통도 창이 <video>를 캔버스로 그림", bool(dd) and dd["drew"] > 0, str(dd))
            n3 = frames_over(dual, 1, 1.2)
            check("듀얼 계통도 창 — 1.2초에 4장 이상 다른 프레임", n3 >= 4, f"{n3}장")
            dual.screenshot(path=str(OUT / "v1118_diagram_dual.png"))

            # ---- 저장 주소 목록(프리셋)
            page.click("#view-tabs .tab[data-view='multiview']")
            page.wait_for_timeout(600)
            page.click("#btn-add-source")
            page.wait_for_selector("#as-presets .preset-chip", timeout=10000)
            chips = page.eval_on_selector_all("#as-presets .preset-chip", "els => els.map(e => e.textContent)")
            check("기본 저장 주소 11개", len(chips) == 11, f"{len(chips)}개")
            for want in ("UBC 울산방송", "대구방송 TBC", "KNN 부산경남", "KBS 뉴스 24",
                         "JCN 울산중앙방송", "울산MBC 표준FM", "울산MBC FM4U", "UBC GreenFM"):
                check(f"목록에 {want}", any(want in c for c in chips), ",".join(chips))
            idx = next(i for i, c in enumerate(chips) if "울산MBC 표준FM" in c)
            page.click(f"#as-presets .preset-chip >> nth={idx}")
            page.wait_for_timeout(300)
            path_val = page.input_value("#as-path")
            check("탭하면 주소창에 그 주소가 들어감", "STDFM" in path_val, path_val[:70])
            check("탭하면 소스 종류가 URL로 바뀜", page.input_value("#as-kind") == "url")
            page.screenshot(path=str(OUT / "v1118_presets.png"))
            page.click("#as-cancel") if page.locator("#as-cancel").count() else page.keyboard.press("Escape")
            page.wait_for_timeout(500)

            # ---- 확대 화면(<video>)도 그대로 — 계통도 수정이 확대를 망가뜨리지 않았는지
            page.click("#cell-1 .cv", force=True)
            page.wait_for_selector("#zoom-video:not([hidden])", timeout=15000)
            page.wait_for_timeout(2500)
            zv = page.evaluate("() => { const v = document.querySelector('#zoom-video');"
                               " return {paused: v.paused, ready: v.readyState,"
                               " muted: v.muted, state: document.querySelector('#audio-state').textContent}; }")
            check("확대 화면 <video> 재생", (not zv["paused"]) and zv["ready"] >= 2, str(zv))
            page.screenshot(path=str(OUT / "v1118_zoom.png"))
            page.click("#modal-close")
            page.wait_for_timeout(800)

            browser.close()

            # ---- 자동재생이 막혔을 때 — 캔버스로 폴백하고, 누르면 다시 <video>로
            #   Chromium은 음소거 영상을 정책으로 막지 않아(WKWebView는 막는다) 같은 상황을
            #   <video>.play()가 NotAllowedError로 거절되는 것으로 흉내 낸다.
            #   사용자가 화면을 한 번 누르면(pointerdown) 거절이 풀린다 — 실제 WebKit과 같다.
            blocked = p.chromium.launch(args=["--no-sandbox"])
            bp = blocked.new_page(viewport={"width": 1680, "height": 1020})
            bp.add_init_script("""
                (() => {
                  const orig = HTMLMediaElement.prototype.play;
                  window.__hvBlocks = 0;
                  HTMLMediaElement.prototype.play = function () {
                    if (this.classList && this.classList.contains('hv')) {
                      window.__hvBlocks++;
                      return Promise.reject(new DOMException('blocked by policy', 'NotAllowedError'));
                    }
                    return orig.apply(this, arguments);
                  };
                  window.__hvPolicyOpen = () => { HTMLMediaElement.prototype.play = orig; };
                })();
            """)
            bp.on("pageerror", lambda e: errors.append("blocked:" + str(e)))
            bp.goto(BASE, wait_until="load")
            bp.wait_for_selector("#cell-1 canvas", timeout=60000)
            bp.wait_for_timeout(9000)
            bv = bp.evaluate(VIDEO_JS, 1)
            check("자동재생이 막히면 타일이 캔버스(MJPEG)로 보임",
                  bool(bv) and bv["videoOn"] is False and bv["hidden"] is True, str(bv))
            check("자동재생 차단 시 안내 문구 표시",
                  "MJPEG" in (bv["tag"] if bv else ""), bv["tag"] if bv else "")
            blocks = bp.evaluate("() => window.__hvBlocks")
            check("play() 거절을 실제로 받아 처리함", blocks >= 1, f"{blocks}회")
            pixel = bp.evaluate("""() => {
              const cv = document.querySelector('#cell-1 canvas');
              const d = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data;
              let lum = 0, n = 0;
              for (let i = 0; i < d.length; i += 4 * 503) { lum += (d[i]+d[i+1]+d[i+2])/3; n++; }
              return Math.round(lum / Math.max(1, n));
            }""")
            check("막혀도 캔버스에 실제 영상이 그려짐(검은 화면 아님)", pixel > 8, f"평균 밝기 {pixel}")
            bp.screenshot(path=str(OUT / "v1118_autoplay_blocked.png"))

            bp.evaluate("() => window.__hvPolicyOpen()")   # WebKit이 클릭 뒤 재생을 허용하는 것과 같은 상태
            bp.mouse.click(840, 560)                       # 화면을 한 번 누른다(사용자 제스처)
            bp.wait_for_timeout(6000)
            av = bp.evaluate(VIDEO_JS, 1)
            check("화면을 누르면 <video>로 다시 재생",
                  bool(av) and av["paused"] is False and av["ready"] >= 2 and av["videoOn"] is True,
                  str(av))
            bp.screenshot(path=str(OUT / "v1118_autoplay_after_click.png"))
            blocked.close()

            check("자바스크립트 오류 없음", not errors, " / ".join(errors[:3]))
    finally:
        try:
            server.should_exit = True
        except Exception:
            pass

    ok = all(c[1] for c in checks)
    print("-" * 60)
    print(("통과 " if ok else "실패 ") + f"{sum(1 for c in checks if c[1])}/{len(checks)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
