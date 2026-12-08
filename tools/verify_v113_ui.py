"""v1.1.3 화면 검증 — 실제 Chromium으로 [설정]의 화질·부하 모드 선택을 확인한다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v113_ui.py

확인 항목
  · 상단 버전 표시가 v1.1.3
  · [설정] → 맨 위 ‘감시 화면 화질·부하’에 세 모드(저부하·보통·고화질 원본)와
    스펙(480p/15fps·720p/20fps·1080p/30fps)·용도 한 줄이 보이고, 기본은 저부하
  · 모드를 바꿔 [이 모드로 적용] → API·실행 중 워커에 즉시 반영, 채널 JPEG 해상도도 바뀜
  · 페이지 오류(자바스크립트 예외) 0건, 멀티뷰어 타일 정상 표시

스크린샷: downloads/v113_preview_quality.png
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
RUNTIME = ROOT / "runtime_uicheck_v113"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v113_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor.config import Config, VERSION  # noqa: E402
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


def api(path: str, body: dict | None = None, method: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def wait_health(timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


def jpeg_hw(jpeg: bytes) -> tuple[int, int]:
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    return (0, 0) if img is None else (int(img.shape[0]), int(img.shape[1]))


def make_1080p(folder: Path) -> Path | None:
    """1080p 30fps 합성 영상 — 화질 모드가 실제로 해상도를 바꾸는지 확인한다."""
    import subprocess
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "hd1080.mp4"
    cmd = [exe, "-y", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=6",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=240, check=True)
    except Exception:
        return None
    return out if out.exists() else None


def wait_jpeg(worker, timeout: float = 20.0) -> tuple[int, int]:
    end = time.time() + timeout
    while time.time() < end:
        hw = jpeg_hw(worker.jpeg or b"")
        if hw[0]:
            return hw
        time.sleep(0.2)
    return (0, 0)


def set_profile(page, key: str) -> None:
    page.click(f'#pv-wrap .pv-card[data-pv="{key}"]')
    page.click("#pv-save")
    page.wait_for_timeout(1400)


def main() -> int:
    cfg = Config()
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1

    # CH8에 1080p 30fps 시험 영상을 물려 화질 모드의 실제 해상도 변화를 본다.
    hd = make_1080p(RUNTIME / "videos")
    if hd:
        app.state.engine.set_source(8, str(hd))
        w8 = app.state.engine.workers[8]
        hw = wait_jpeg(w8)
        check("CH8 1080p 입력 시작", hw[0] > 0, f"{hw[0]}×{hw[1]}")
    else:
        w8 = None
        check("CH8 1080p 시험 영상 준비", False, "ffmpeg 없음")

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 980})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2500)

            check("상단 버전 v1.1.3", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))

            # ---- 설정 → 화질·부하 모드
            page.click("#btn-settings")
            page.wait_for_selector("#pv-wrap .pv-card", timeout=10000)
            cards = page.eval_on_selector_all(
                "#pv-wrap .pv-card",
                "els => els.map(e => [e.dataset.pv, e.innerText.replace(/\\n/g, ' ').trim()])")
            check("모드 카드 3개", len(cards) == 3, json.dumps(cards, ensure_ascii=False)[:160])
            check("모드 순서 low·medium·high",
                  [c[0] for c in cards] == ["low", "medium", "high"], str([c[0] for c in cards]))
            joined = " ".join(c[1] for c in cards)
            for token in ("저부하", "480p", "15fps", "보통", "720p", "20fps",
                          "고화질 원본", "1080p", "30fps"):
                check(f"카드에 '{token}' 표시", token in joined, joined[:160])
            check("각 모드에 용도 한 줄", all(len(c[1]) > 24 for c in cards),
                  str([len(c[1]) for c in cards]))
            check("기본값은 저부하(low)", page.is_checked('#pv-wrap input[value="low"]'),
                  page.inner_text("#pv-now"))
            page.screenshot(path=str(OUT / "v113_preview_quality.png"))

            # ---- medium으로 바꿔 적용 → 즉시 반영
            set_profile(page, "medium")
            saved = api("/api/settings")
            check("저장 — preview.profile=medium",
                  saved["settings"]["preview"]["profile"] == "medium",
                  saved["settings"]["preview"]["profile"])
            w1 = app.state.engine.workers[1]
            check("실행 중 워커 프로필 즉시 변경", w1._profile.get("key") == "medium",
                  str(w1._profile.get("key")))
            msg = page.inner_text("#pv-msg")
            check("적용 안내 문구", "적용했습니다" in msg, msg[:80])
            if w8 is not None:
                hw = wait_jpeg(w8, 8.0)
                check("1080p 채널 — 보통(720p) 프리뷰", hw[0] == 720,
                      f"{hw[0]}×{hw[1]}")
            page.wait_for_timeout(600)
            page.screenshot(path=str(OUT / "v113_preview_quality.png"))

            # ---- high → low 되돌리기
            set_profile(page, "high")
            if w8 is not None:
                hw = wait_jpeg(w8, 8.0)
                check("1080p 채널 — 고화질 원본(1080p) 프리뷰", hw[0] == 1080, f"{hw[0]}×{hw[1]}")

            set_profile(page, "low")
            prof = api("/api/settings")["settings"]["preview"]["profile"]
            if w8 is not None:
                hw = wait_jpeg(w8, 8.0)
                check("1080p 채널 — 저부하(480p)로 되돌림", prof == "low" and hw[0] == 480,
                      f"{prof} / {hw[0]}×{hw[1]}")
                thumb = cv2.resize(cv2.imdecode(np.frombuffer(w8.jpeg or b"", np.uint8),
                                                cv2.IMREAD_COLOR), (480, 270))
                cv2.imwrite(str(OUT / "v113_preview_480p_frame.png"), thumb)
            else:
                check("저부하로 되돌림 — 저장", prof == "low", prof)

            # ---- 화면이 살아 있는지(멀티뷰어 타일)
            page.click("#drawer-close")
            page.wait_for_timeout(1200)
            page.wait_for_selector("#cell-1 canvas", timeout=10000)
            ok_tiles = page.eval_on_selector_all("#grid-main .cell", "els => els.length")
            check("멀티뷰어 타일 8개 표시", ok_tiles >= 8, f"{ok_tiles}개")

            check("페이지 오류 0건", not errors, " / ".join(errors)[:200])
            browser.close()
    finally:
        server.should_exit = True
        th.join(timeout=10)

    bad = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} 통과")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
