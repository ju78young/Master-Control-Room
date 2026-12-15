"""v1.2.0 화면 시험 — 계통도 30fps · [고화질]↔[절약 모드] · 설정 화면 VPN 안내.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \\
      python3 tools/verify_v120_ui.py

확인 항목
  · 상단 버전 v1.2.0 · 멀티뷰어가 <video>로 재생된다
  · 계통도 노드 캔버스가 움직이되 **33ms(30fps) 간격**으로만 복사한다(minMs=33)
  · [절약 모드]를 누르면: 타일 <video>가 모두 꺼지고(/ws/video?saver=1),
    캔버스 프리뷰만 1초 2장으로 갱신된다 — 새로고침해도 유지(localStorage)
  · 절약 모드에서도 **확대(모달)는 원본 영상**으로 보고 안내 문구가 뜬다
  · [고화질]로 돌아오면 타일 영상이 다시 재생된다
  · 설정 화면에 외부 VPN 접속 안내(회사 VPN · 8080 포트)가 보인다

스크린샷: downloads/v120_multiview.png, v120_diagram.png, v120_saver.png,
          v120_saver_zoom.png, v120_settings_vpn.png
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
RUNTIME = ROOT / "runtime_uicheck_v120"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v120_home"))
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


def wait_health(timeout: float = 60.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


def api(path: str):
    with urllib.request.urlopen(BASE + path, timeout=20) as r:
        return json.loads(r.read().decode())


# 타일 캔버스(프리뷰 JPEG가 그려지는 곳)의 화면 서명
TILE_SIGN_JS = """
(sel) => {
  const cv = document.querySelector(sel);
  if (!cv || typeof cv.getContext !== 'function') return null;
  const ctx = cv.getContext('2d');
  let d;
  try { d = ctx.getImageData(0, 0, cv.width, cv.height).data; } catch (e) { return null; }
  let h = 0, lum = 0, n = 0;
  for (let i = 0; i < d.length; i += 4 * 499) {
    h = (h * 31 + d[i] + d[i + 1] * 3 + d[i + 2] * 7) % 1000000007;
    lum += (d[i] + d[i + 1] + d[i + 2]) / 3; n++;
  }
  return {h, lum: Math.round(lum / Math.max(1, n))};
}
"""

VIDEO_JS = """
(ch) => {
  const cell = document.querySelector('#cell-' + ch);
  if (!cell) return null;
  const v = cell.querySelector('video.hv');
  const cv = cell.querySelector('.cv');
  return v ? {hidden: v.hidden, paused: v.paused, ready: v.readyState,
              videoOn: cv ? cv.classList.contains('video-on') : false,
              time: v.currentTime, w: v.videoWidth,
              src: (v.currentSrc || v.src || '').slice(0, 90)} : null;
}
"""


def frames_over(page, selector: str, seconds: float, every: float = 0.08) -> int:
    """캔버스가 seconds 동안 몇 번이나 '다른 그림'이 되었나."""
    seen = set()
    end = time.time() + seconds
    while time.time() < end:
        s = page.evaluate(TILE_SIGN_JS, selector)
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
            # 이 시험은 새 브라우저 프로필에서 시작하므로 화질 모드는 기본값(고화질)이다.
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=60000)
            page.wait_for_timeout(6000)

            # ---------------------------------------------------- 1) 기본(고화질)
            check("상단 버전", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))
            check("화질 토글 버튼 기본값 [고화질]",
                  page.inner_text("#btn-quality").strip() == "고화질",
                  page.inner_text("#btn-quality"))
            v1 = page.evaluate(VIDEO_JS, 1)
            check("멀티뷰어 CH1 <video> 재생(고화질)",
                  bool(v1) and not v1["paused"] and v1["ready"] >= 2, str(v1))
            on = page.evaluate("() => window.__sdiVideoState().on")
            check("여러 채널 동시 <video> 재생", len(on) >= 6, str(on))
            q0 = page.evaluate("() => window.__sdiQuality()")
            check("기본 화질 모드 = full · saver= 없는 /ws/video",
                  q0["mode"] == "full" and "saver=" not in q0["ws"], str(q0))
            page.screenshot(path=str(OUT / "v120_multiview.png"))

            # ---------------------------------------------------- 2) 계통도 30fps
            page.click("#view-tabs .tab[data-view='diagram']")
            page.wait_for_timeout(2500)
            dg = page.evaluate("() => window.__sdiDiagramVideo()")
            check("계통도 캔버스가 <video>를 그림(drew>0)", bool(dg) and dg["drew"] > 0, str(dg))
            check("계통도 복사 간격 33ms(30fps)", bool(dg) and dg["minMs"] == 33, str(dg and dg["minMs"]))
            t_a = page.evaluate("() => window.__sdiDiagramVideo().last")
            page.wait_for_timeout(120)
            t_b = page.evaluate("() => window.__sdiDiagramVideo().last")
            check("복사 주기가 33ms 이상 벌어져 있음", bool(t_a and t_b and (t_b - t_a) >= 30),
                  f"{(t_b - t_a) if (t_a and t_b) else '?'}ms")
            n_dg = frames_over(page, "#node-1 canvas.node-canvas", 1.2)
            check("계통도 영상이 계속 움직임(1.2초에 4장 이상)", n_dg >= 4, f"{n_dg}장")
            page.screenshot(path=str(OUT / "v120_diagram.png"))
            page.click("#view-tabs .tab[data-view='multiview']")
            page.wait_for_timeout(800)

            # ---------------------------------------------------- 3) 절약 모드
            page.click("#btn-quality")
            page.wait_for_timeout(1500)
            q1 = page.evaluate("() => window.__sdiQuality()")
            check("토글 → 절약 모드", q1["mode"] == "saver" and q1["saver"] is True, str(q1))
            check("절약 모드는 /ws/video?saver=1 로 다시 연결", "saver=1" in q1["ws"], q1["ws"])
            check("절약 모드에서 타일 <video> 재생 0개", q1["drawing"] == 0, str(q1["drawing"]))
            on2 = page.evaluate("() => window.__sdiVideoState().on")
            check("타일 <video> 목록이 비었음", len(on2) == 0, str(on2))
            v2 = page.evaluate(VIDEO_JS, 1)
            check("CH1 <video>가 숨겨짐(원본 스트림 미수신)", bool(v2) and v2["hidden"], str(v2))
            check("버튼 글자가 [절약 모드]", page.inner_text("#btn-quality").strip() == "절약 모드",
                  page.inner_text("#btn-quality"))
            page.wait_for_timeout(1200)
            n_sv = frames_over(page, "#cell-1 .cv canvas", 2.0)
            check("절약 모드 캔버스가 프리뷰로 갱신됨(2초에 2~8장)", 1 <= n_sv <= 8, f"{n_sv}장")
            check("화면 상태: saver-mode 클래스",
                  "saver-mode" in page.evaluate("() => document.body.className"),
                  page.evaluate("() => document.body.className"))
            page.screenshot(path=str(OUT / "v120_saver.png"))

            # 새로고침해도 유지(localStorage)
            page.reload(wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=60000)
            page.wait_for_timeout(4000)
            q2 = page.evaluate("() => window.__sdiQuality()")
            check("새로고침해도 절약 모드 유지", q2["saver"] is True and "saver=1" in q2["ws"], str(q2))

            # ---------------------------------------------------- 4) 확대 화면은 원본
            page.click("#cell-1")
            page.wait_for_timeout(2500)
            zv = page.evaluate("""() => {
              const v = document.querySelector('#zoom-video');
              return v ? {hidden: v.hidden, paused: v.paused, ready: v.readyState,
                          w: v.videoWidth, src: (v.currentSrc || '').slice(0, 80)} : null;
            }""")
            check("절약 모드에서도 확대 화면은 원본 영상",
                  bool(zv) and not zv["hidden"] and not zv["paused"] and zv["w"] > 0, str(zv))
            meta = page.inner_text("#modal-meta")
            check("확대 화면에 절약 모드 안내 문구",
                  "이 확대 화면만 원본 영상으로" in meta, meta[-90:].replace("\n", " "))
            page.screenshot(path=str(OUT / "v120_saver_zoom.png"))
            page.click("#modal-close")
            page.wait_for_timeout(700)

            # ---------------------------------------------------- 5) 고화질로 복귀
            page.click("#btn-quality")
            page.wait_for_timeout(4000)
            q3 = page.evaluate("() => window.__sdiQuality()")
            on3 = page.evaluate("() => window.__sdiVideoState().on")
            check("토글 → 고화질 복귀", q3["mode"] == "full" and "saver=" not in q3["ws"], str(q3))
            check("고화질 복귀 후 다시 <video> 재생", len(on3) >= 6 and q3["drawing"] >= 6,
                  f"{len(on3)}채널 / 그리는 중 {q3['drawing']}")

            # ---------------------------------------------------- 6) 설정 화면 VPN 안내
            page.click("#btn-settings")
            page.wait_for_timeout(2500)
            vpn = page.inner_text("#vpn-note")
            check("설정 화면에 외부 VPN 접속 안내", "회사 VPN" in vpn and "8080" in vpn,
                  vpn[:60].replace("\n", " "))
            page.locator("#vpn-note").scroll_into_view_if_needed()
            page.wait_for_timeout(600)
            page.screenshot(path=str(OUT / "v120_settings_vpn.png"))
            page.locator("#vpn-note").screenshot(path=str(OUT / "v120_vpn_note.png"))

            # ---------------------------------------------------- 7) 폰 화면(외부 접속)에서도
            phone = browser.new_page(viewport={"width": 390, "height": 844})
            phone.on("pageerror", lambda e: errors.append("phone:" + str(e)))
            phone.goto(BASE, wait_until="load")
            phone.wait_for_selector("#cell-1 canvas", timeout=60000)
            phone.wait_for_timeout(4000)
            box = phone.locator("#btn-quality").bounding_box()
            check("폰 화면에서도 화질 토글 버튼이 보인다",
                  bool(box) and box["width"] > 30 and (box["x"] + box["width"]) <= 390, str(box))
            phone.click("#btn-quality")
            phone.wait_for_timeout(1800)
            qp = phone.evaluate("() => window.__sdiQuality()")
            check("폰에서 누르면 절약 모드로 바뀐다",
                  qp["saver"] is True and "saver=1" in qp["ws"], str(qp))
            phone.screenshot(path=str(OUT / "v120_phone_saver.png"))
            phone.close()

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
    if bad:
        for name, _ok, detail in bad:
            print("  실패:", name, detail)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
