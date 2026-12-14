"""v1.1.17 화면 시험 — 브라우저 <video> GPU 직접 재생 · MJPEG 폴백 · 알림 토글 · 저장 주소 목록.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \\
      python3 tools/verify_v1117_ui.py

확인 항목
  · 멀티뷰어 타일이 <video>로 재생되고(로컬 파일), 캔버스는 숨는다 → GPU 직접 재생
  · HLS(.m3u8) 채널이 앱 안 hls.js 번들 + 서버 프록시(/api/ch/{ch}/stream)로 재생된다
  · 재생할 수 없는 입력(브라우저가 못 여는 형식)은 MJPEG(canvas)로 조용히 폴백한다
  · 확대 화면: <video> 표시 + [소리 켜기]로 음소거 해제(립싱크 일치 안내)
  · 멀티뷰어 타일의 알림 토글(🔔/🔕)이 서버에 저장되고 표시가 바뀐다
  · 저장 주소 목록: 기본 지역민방 온에어 8개 · 탭하면 주소가 들어감 · [수정]으로 URL 변경이 저장됨
  · 15종 레이아웃에서 <video> 타일이 격자 안에 있고 겹치지 않는다
  · 페이지 자바스크립트 오류 0건

스크린샷: downloads/v1117_multiview.png, v1117_zoom.png, v1117_presets.png,
          v1117_alarm_off.png, v1117_hls.png
"""
from __future__ import annotations

import functools
import http.server
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/workspace/downloads")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v1117"
WORK = ROOT / "runtime_uicheck_v1117_media"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v1117_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor import gpu, layouts  # noqa: E402
from sdi_monitor.config import SAMPLES_DIR, VERSION, Config  # noqa: E402
from sdi_monitor.server import create_app  # noqa: E402
from sdi_monitor.sysenv import find_ffmpeg  # noqa: E402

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


def make_hls() -> Path | None:
    """샘플 mp4 → 진짜 HLS(플레이리스트 + 세그먼트). 인터넷 없이 HLS 경로를 시험한다."""
    ff = find_ffmpeg()
    if not ff:
        return None
    out = WORK / "hls" / "index.m3u8"
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(SAMPLES_DIR / "ch2.mp4"),
           "-t", "8", "-c:v", "libx264", "-preset", "veryfast", "-g", "30", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0",
           "-hls_segment_filename", str(out.parent / "seg%03d.ts"), str(out)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if p.returncode != 0 or not out.is_file():
        print("HLS 생성 실패:", p.stderr[-300:])
        return None
    return out


def start_media_server(directory: Path) -> str:
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k):
            pass

    handler = functools.partial(Quiet, directory=str(directory))
    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}"


GEOM_JS = """
() => {
  const g = document.querySelector('#grid-main');
  const gr = g.getBoundingClientRect();
  const cells = Array.from(g.querySelectorAll('.cell:not(.empty)')).map(el => {
    const r = el.getBoundingClientRect();
    return {id: el.id, x: Math.round(r.x - gr.x), y: Math.round(r.y - gr.y),
            w: Math.round(r.width), h: Math.round(r.height)};
  });
  return {grid: {w: Math.round(gr.width), h: Math.round(gr.height)}, cells,
          label: document.querySelector('#mv-count').textContent};
}
"""

VIDEO_JS = """
(ch) => {
  const cell = document.querySelector('#cell-' + ch);
  if (!cell) return null;
  const v = cell.querySelector('video.hv');
  const cv = cell.querySelector('.cv');
  return v ? {hidden: v.hidden, paused: v.paused, ready: v.readyState,
              time: v.currentTime, muted: v.muted, src: (v.currentSrc || v.src || '').slice(0, 120),
              videoOn: cv.classList.contains('video-on'),
              loop: v.loop, w: v.videoWidth, h: v.videoHeight,
              tag: (cell.querySelector('.video-tag') || {}).textContent || ''} : null;
}
""".lstrip()


def overlap(a: dict, b: dict) -> bool:
    return not (a["x"] + a["w"] <= b["x"] + 1 or b["x"] + b["w"] <= a["x"] + 1
                or a["y"] + a["h"] <= b["y"] + 1 or b["y"] + b["h"] <= a["y"] + 1)


def main() -> int:
    hls = make_hls()
    media_base = start_media_server(WORK) if hls else ""
    cfg = Config()
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
            page = browser.new_page(viewport={"width": 1680, "height": 1020})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append("console:" + m.text) if m.type == "error" else None)
            page.on("dialog", lambda d: d.accept())
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=60000)
            page.wait_for_timeout(4000)

            # ---- 버전·GPU 표시
            check("상단 버전", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))
            gpu_info = page.evaluate("() => window.__sdiGpu()")
            pill = page.inner_text("#gpu-pill") if not page.locator("#gpu-pill").is_hidden() else ""
            check("GPU 표시(있으면 GPU, 없으면 CPU)", bool(pill), f"{pill} · {gpu_info.get('label')}")
            check("GPU 감지 근거를 API가 알려 줌", isinstance(gpu_info.get("hwaccels"), list),
                  str(gpu_info.get("hwaccels"))[:80])

            # ---- 로컬 파일 → <video> 직접 재생
            page.wait_for_timeout(3000)
            v1 = page.evaluate(VIDEO_JS, 1)
            check("CH1 <video> 재생 중", bool(v1) and not v1["paused"] and v1["ready"] >= 2,
                  str(v1))
            check("CH1 캔버스 숨김(video-on)", bool(v1) and v1["videoOn"], str(v1 and v1["videoOn"]))
            check("CH1 영상 크기 확인", bool(v1) and v1["w"] > 0 and v1["h"] > 0,
                  f"{v1['w']}x{v1['h']}" if v1 else "없음")
            check("CH1 무한 반복(loop)", bool(v1) and v1["loop"] is True, str(v1 and v1["loop"]))
            playing = page.evaluate("() => window.__sdiVideoState().on")
            check("여러 채널이 동시에 <video>로 재생", len(playing) >= 4, str(playing))
            page.screenshot(path=str(OUT / "v1117_multiview.png"))

            # ---- HLS: 앱 안 hls.js + 서버 프록시
            if hls and media_base:
                j = api("/api/channels/extras", {"title": "HLS 시험", "kind": "url",
                                                 "path": f"{media_base}/hls/index.m3u8"})
                ch = int(j["channel"]["ch"])
                page.wait_for_timeout(6000)
                plan = api(f"/api/ch/{ch}/play")
                check("HLS 채널 재생 판단 = video/hls",
                      plan["mode"] == "video" and plan["kind"] == "hls", str(plan)[:120])
                hv = page.evaluate(VIDEO_JS, ch)
                check("HLS 채널이 hls.js로 재생", bool(hv) and not hv["paused"] and hv["ready"] >= 2, str(hv))
                body = urllib.request.urlopen(f"{BASE}/api/ch/{ch}/stream", timeout=20).read().decode()
                check("HLS 플레이리스트를 프록시 주소로 바꿔 줌",
                      "/api/ch/%d/seg?u=" % ch in body, body.splitlines()[-1][:80])
                page.screenshot(path=str(OUT / "v1117_hls.png"))

            # ---- 폴백: 브라우저가 못 여는 형식은 MJPEG로
            bad = WORK / "notplayable.mkv"
            bad.write_bytes((SAMPLES_DIR / "ch3.mp4").read_bytes())
            j2 = api("/api/channels/extras", {"title": "폴백 시험", "kind": "file", "path": str(bad)})
            ch2 = int(j2["channel"]["ch"])
            page.wait_for_timeout(4000)
            plan2 = api(f"/api/ch/{ch2}/play")
            v2 = page.evaluate(VIDEO_JS, ch2)
            check("재생 불가 형식은 MJPEG로 폴백", plan2["mode"] == "mjpeg", plan2.get("reason", ""))
            check("폴백 타일은 캔버스로 계속 보임", bool(v2) and v2["videoOn"] is False, str(v2))

            # ---- 확대 + 소리(립싱크)
            page.click("#cell-1 .cv", force=True)
            page.wait_for_selector("#zoom-video:not([hidden])", timeout=15000)
            page.wait_for_timeout(2500)
            zv = page.evaluate("() => { const v = document.querySelector('#zoom-video');"
                               " return {paused: v.paused, muted: v.muted, ready: v.readyState,"
                               " time: v.currentTime, tag: document.querySelector('#zoom-stage')"
                               ".classList.contains('video-on')}; }")
            check("확대 화면 <video> 재생", not zv["paused"] and zv["ready"] >= 2, str(zv))
            page.click("#audio-toggle")
            page.wait_for_timeout(1200)
            zv2 = page.evaluate("() => { const v = document.querySelector('#zoom-video');"
                                " return {muted: v.muted, vol: v.volume, state:"
                                " document.querySelector('#audio-state').textContent}; }")
            check("[소리 켜기] → 음소거 해제(립싱크)", zv2["muted"] is False, str(zv2))
            check("소리 상태에 립싱크 안내", "립싱크" in zv2["state"], zv2["state"])
            page.screenshot(path=str(OUT / "v1117_zoom.png"))
            page.click("#modal-close")
            page.wait_for_timeout(600)

            # ---- 알림 토글
            page.click("#cell-1 .cell-alarm")
            page.wait_for_timeout(1200)
            st = api("/api/state")
            ch1 = next(c for c in st["channels"] if c["ch"] == 1)
            icon = page.inner_text("#cell-1 .cell-alarm")
            check("타일 알림 토글 → 서버 저장(alarm_mute)", ch1["alarm_mute"] is True, str(ch1["alarm_mute"]))
            check("알림 꺼짐 표시(🔕)", icon.strip() == "🔕", icon)
            page.screenshot(path=str(OUT / "v1117_alarm_off.png"))
            page.click("#cell-1 .cell-alarm")
            page.wait_for_timeout(1000)
            ch1 = next(c for c in api("/api/state")["channels"] if c["ch"] == 1)
            check("다시 누르면 알림 켜짐", ch1["alarm_mute"] is False, str(ch1["alarm_mute"]))

            # ---- 저장 주소 목록
            page.click("#btn-add-source")
            page.wait_for_selector("#as-presets .preset-chip", timeout=10000)
            chips = page.eval_on_selector_all("#as-presets .preset-chip", "els => els.map(e => e.textContent)")
            check("기본 저장 주소 8개", len(chips) == 8, str(len(chips)))
            check("UBC 온에어가 기본 목록에 있음", any("UBC" in c for c in chips), str(chips[:3]))
            page.click("#as-presets .preset-chip >> nth=0")
            page.wait_for_timeout(300)
            path_val = page.input_value("#as-path")
            check("탭 한 번으로 주소가 들어감", path_val.startswith("https://"), path_val[:70])
            page.screenshot(path=str(OUT / "v1117_presets.png"))

            # [목록 관리·수정] → 이름/주소 고치기 → 저장 유지
            page.click("#as-manage-preset")
            page.wait_for_selector("#presetdlg:not([hidden])", timeout=10000)
            rows = page.eval_on_selector_all("#preset-list .preset-row", "els => els.length")
            check("저장 목록 창에 8행", rows == 8, str(rows))
            page.click("#preset-list [data-edit] >> nth=0")
            page.fill("#preset-url", "https://stream.ubc.co.kr/hls/ubctvstream/index2.m3u8")
            page.screenshot(path=str(OUT / "v1117_preset_edit.png"))
            page.click("#preset-save-edit")
            page.wait_for_timeout(1200)
            saved = api("/api/presets")["presets"][0]
            check("URL 수정이 저장됨", saved["url"].endswith("index2.m3u8"), saved["url"])
            check("수정해도 이름은 유지", saved["name"] == "UBC 울산방송", saved["name"])
            page.click("#preset-close")

            # ---- 15종 레이아웃에서 <video> 타일이 격자 안·겹침 없음
            bad_layouts: list[str] = []
            playing_layouts: list[str] = []
            for key in layouts.LAYOUT_ORDER:
                page.select_option("#layout-select", key)
                page.wait_for_timeout(500)
                geo = page.evaluate(GEOM_JS)
                cells = geo["cells"]
                for i, a in enumerate(cells):
                    if a["x"] < -1 or a["y"] < -1 or a["x"] + a["w"] > geo["grid"]["w"] + 2 \
                            or a["y"] + a["h"] > geo["grid"]["h"] + 2:
                        bad_layouts.append(f"{key}:{a['id']} 격자 밖")
                    for b in cells[i + 1:]:
                        if overlap(a, b):
                            bad_layouts.append(f"{key}:{a['id']}↔{b['id']} 겹침")
                st = page.evaluate(VIDEO_JS, 1)
                if not st or st["paused"] or st["ready"] < 2:
                    bad_layouts.append(f"{key}: CH1 재생 끊김")
                else:
                    playing_layouts.append(key)
            check("15종 레이아웃 — 타일 격자 안·겹침 없음", not bad_layouts, " / ".join(bad_layouts[:3]))
            check("15종 모두에서 <video> 재생 유지", len(playing_layouts) == len(layouts.LAYOUT_ORDER),
                  f"{len(playing_layouts)}/{len(layouts.LAYOUT_ORDER)}")
            page.select_option("#layout-select", "even-2x4")
            page.wait_for_timeout(600)
            page.screenshot(path=str(OUT / "v1117_layouts.png"))

            check("자바스크립트 오류 없음", not errors, " / ".join(errors[:3]))
            browser.close()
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
