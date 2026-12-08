"""v1.1.2 화면 검증 — 실제 Chromium으로 [장애 기준] 표와 그레이+톤 타일을 확인한다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v112_ui.py

확인 항목
  · 상단 버전 표시가 v1.1.2
  · [설정] → [장애 기준] 탭에 항목별 표(지속 초·등급·알림·세부 기준)가 보이고,
    지금 설정 요약(1등급/2등급)이 함께 나온다
  · 지속 시간·등급을 바꾸고 [저장] → API·워커에 즉시 반영, [기본값 복원]으로 되돌아감
  · 그레이+톤 영상으로 바꾼 채널 타일에 **테스트 패턴**이 뜨고 장애로 잡히지 않음
  · 그레이+무음 영상은 장애(무음)로 잡힘 — 예외가 무음까지 덮지 않는다
  · 페이지 오류(자바스크립트 예외) 0건

스크린샷: downloads/v112_alarm_rules.png · v112_gray_tone_ok.png · v112_gray_silence_fault.png
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/workspace/downloads")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v112"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v112_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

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


def make_video(folder: Path, name: str, audio: str) -> Path | None:
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None
    out = folder / name
    cmd = [exe, "-y", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=15:d=6"]
    if audio == "tone":
        cmd += ["-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000:duration=6"]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "6"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)]
    subprocess.run(cmd, capture_output=True, timeout=180, check=True)
    return out if out.exists() else None


def wait_tile_text(page, ch: int, want: str, timeout: float = 25.0) -> str:
    end = time.time() + timeout
    text = ""
    while time.time() < end:
        try:
            text = page.inner_text(f"#cell-{ch} .st-text")
        except Exception:
            text = ""
        if want in text:
            return text
        page.wait_for_timeout(400)
    return text


def main() -> int:
    videos = RUNTIME / "videos"
    videos.mkdir(parents=True, exist_ok=True)
    tone = make_video(videos, "gray_tone.mp4", "tone")
    silent = make_video(videos, "gray_silent.mp4", "silence")
    check("시험 영상 준비(그레이+톤 / 그레이+무음)", bool(tone and silent),
          f"{tone.name if tone else '-'} / {silent.name if silent else '-'}")
    if not (tone and silent):
        return 1

    cfg = Config()
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2500)

            check("상단 버전 v1.1.2", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))

            # ---- 장애 기준 표
            page.click("#btn-settings")
            page.click('.dtab[data-panel="rules"]')
            page.wait_for_selector("#panel-rules .rule[data-key=black]", timeout=10000)
            summary = page.inner_text("#rule-sum")
            check("요약 — 1등급/2등급 기준 표시", "1등급" in summary and "2등급" in summary,
                  summary.replace("\n", " | ")[:130])
            black_sec = page.input_value('#panel-rules [data-key="black"] [data-sec]')
            check("블랙 기본 지속 시간 3.0초", black_sec.startswith("3.0"), black_sec)
            rows = page.eval_on_selector_all("#panel-rules .rule", "els => els.length")
            check("항목 9개가 모두 표에 있음", rows == 9, f"{rows}개")
            grade_opts = page.eval_on_selector_all(
                '#panel-rules [data-key="black"] [data-grade] option', "els => els.map(e => e.textContent)")
            check("등급 선택 — 1등급/2등급/경고", grade_opts == ["1등급", "2등급", "경고"], "/".join(grade_opts))
            gt_checked = page.is_checked("#ex-gray-tone")
            check("그레이+톤 정상 예외 기본 켜짐", gt_checked, str(gt_checked))
            page.screenshot(path=str(OUT / "v112_alarm_rules.png"))

            # ---- 값 바꿔 저장 → 즉시 반영
            page.fill('#panel-rules [data-key="black"] [data-sec]', "4.5")
            page.select_option('#panel-rules [data-key="black"] [data-grade]', "2")
            page.click('#panel-rules .rch[data-ch="5"] .rchip[data-ex-key="silence"]')
            page.click("#rules-save")
            page.wait_for_timeout(1200)
            saved = api("/api/settings")["settings"]
            check("저장 — 블랙 4.5초", saved["issues"]["black"]["sec"] == 4.5,
                  str(saved["issues"]["black"]["sec"]))
            check("저장 — 블랙 2등급", saved["issues"]["black"]["grade"] == 2,
                  str(saved["issues"]["black"]["grade"]))
            check("저장 — CH5 무음 제외", saved["channel_rules"].get("5", {}).get("exclude") == ["silence"],
                  json.dumps(saved["channel_rules"].get("5", {}), ensure_ascii=False))
            w = app.state.engine.workers[1]
            check("실행 중 워커에 즉시 반영", w.issue_cfg["black"]["sec"] == 4.5 and w.rules.black_sec == 4.5,
                  f"{w.issue_cfg['black']['sec']} / {w.rules.black_sec}")
            msg = page.inner_text("#rules-msg")
            check("저장 안내 문구", "저장했습니다" in msg, msg[:80])

            page.click("#rules-reset")
            page.wait_for_timeout(1200)
            restored = api("/api/settings")["settings"]
            check("기본값 복원", restored["issues"]["black"]["sec"] == 3.0
                  and restored["issues"]["black"]["grade"] == 1
                  and restored["channel_rules"] == {},
                  f"{restored['issues']['black']['sec']}초 / {restored['issues']['black']['grade']}등급")

            # ---- 그레이 + 톤 → 정상(테스트 패턴)
            page.click("#drawer-close")          # 표를 닫고 멀티뷰어 타일로 확인한다
            page.wait_for_timeout(500)
            api("/api/channels/8/input", {"kind": "file", "path": str(tone)})
            text = wait_tile_text(page, 8, "테스트 패턴", 30)
            check("그레이+톤 타일 = 테스트 패턴", "테스트 패턴" in text, text)
            state = api("/api/state")
            ch8 = next(c for c in state["channels"] if c["ch"] == 8)
            check("그레이+톤 — 장애 없음", ch8["issues"] == [] and ch8["status"] == "ok",
                  f"{ch8['status']} {ch8['issues']}")
            check("그레이+톤 — test_pattern 플래그", ch8["test_pattern"] is True, json.dumps(ch8["gray_tone"], ensure_ascii=False)[:110])
            page.wait_for_timeout(2500)          # 새 화면(회색)이 타일에 그려질 때까지
            page.screenshot(path=str(OUT / "v112_gray_tone_ok.png"))

            # ---- 그레이 + 무음 → 장애
            api("/api/channels/8/input", {"kind": "file", "path": str(silent)})
            text = wait_tile_text(page, 8, "무음", 30)
            state = api("/api/state")
            ch8 = next(c for c in state["channels"] if c["ch"] == 8)
            kinds = [i["type"] for i in ch8["issues"]]
            check("그레이+무음 = 장애(무음)", "silence" in kinds and ch8["status"] != "ok",
                  f"{ch8['status']} {kinds}")
            check("그레이+무음 — 테스트 패턴 아님", ch8["test_pattern"] is False, str(ch8["test_pattern"]))
            page.wait_for_timeout(2000)
            page.screenshot(path=str(OUT / "v112_gray_silence_fault.png"))
            check("타일 상태 문구", "무음" in text or "프리즈" in text, text)
            browser.close()
    finally:
        server.should_exit = True
        th.join(10)

    check("자바스크립트 오류 0건", not errors, "; ".join(errors[:3]))
    bad = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} 통과")
    for name, ok, detail in bad:
        print("  실패:", name, detail)
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
