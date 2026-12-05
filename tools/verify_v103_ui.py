"""v1.0.3 화면 검증 — 실제 Chromium으로 서버에 접속해 입력 패널을 직접 눌러 확인한다.

    python tools/verify_v103_ui.py

서버(임시 runtime)를 띄우고, Playwright로
  · 입력 종류 4가지 표시 / 보드 미감지 시 SDI 비활성
  · 종류를 고르기만 해서는 적용되지 않음
  · 로컬 파일 적용 → 배지·소스명·멀티뷰어 즉시 갱신
  · 테스트 영상으로 복귀(샘플 파일)
  · URL 적용 → 끊김/오류 사유 표시
  · 8채널 일괄 적용 결과(성공 N건·실패 M건)
  · 포트 중복 경고
  · 계통도/멀티뷰어 반영
을 확인하고 downloads/에 스크린샷을 남긴다.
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
RUNTIME = ROOT / "runtime_uicheck"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"
SAMPLE = ROOT / "samples"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("LD_LIBRARY_PATH",
                      "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")

checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, bool(ok), detail))
    print(("  OK  " if ok else " FAIL ") + name + (f"  [{detail}]" if detail else ""))


def api(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode())


def state_ch(ch: int) -> dict:
    return api("/api/state")["channels"][ch - 1]


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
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


def main() -> int:
    from playwright.sync_api import sync_playwright

    shutil.rmtree(RUNTIME, ignore_errors=True)
    log = open(RUNTIME.parent / "_uicheck_server.log", "wb")
    srv = subprocess.Popen([sys.executable, "-m", "sdi_monitor", "--port", str(PORT),
                            "--no-browser"], cwd=str(ROOT), stdout=log, stderr=log)
    try:
        if not wait_health():
            print("서버가 뜨지 않았습니다 — 로그:")
            print((RUNTIME.parent / "_uicheck_server.log").read_text(errors="ignore")[-2000:])
            return 1
        # 8채널이 샘플을 읽어 '수신 중'이 될 때까지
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
            page.goto(BASE + "/", wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=20000)
            time.sleep(3.0)

            # ---- 입력 패널 열기
            page.click("#btn-settings")
            page.wait_for_selector("#drawer", state="visible")
            page.click('.dtab[data-panel="input"]')
            page.wait_for_selector('#panel-input select[data-in-kind="1"]')
            time.sleep(2.5)          # 장치 검색(자동) 결과 반영
            page.mouse.wheel(0, 260)
            time.sleep(0.6)
            page.screenshot(path=str(OUT / "_ui_probe_panel.png"))

            kinds = page.eval_on_selector_all(
                '#panel-input select[data-in-kind="1"] option',
                "els => els.map(e => ({v: e.value, t: e.textContent, d: e.disabled}))")
            check("입력 종류 4가지", [k["v"] for k in kinds] == ["sample", "file", "url", "decklink"],
                  str([k["t"] for k in kinds]))
            sdi = next((k for k in kinds if k["v"] == "decklink"), {})
            check("보드 미감지 → SDI 보드 선택지 비활성", sdi.get("d") is True, str(sdi))
            check("보드 미감지 → 전체 SDI 보드 버튼 비활성",
                  page.is_disabled("#in-all-board"))
            check("입력 상태 표시(수신 중)",
                  "수신 중" in page.inner_text('#panel-input [data-row="1"] .in-h'))

            # ---- 종류만 고르면 적용되지 않는다
            before = state_ch(1)
            page.select_option('#panel-input select[data-in-kind="1"]', "file")
            page.wait_for_selector('#panel-input input[data-in-path="1"]')
            time.sleep(1.5)
            after = state_ch(1)
            check("종류 선택만으로는 적용되지 않음",
                  after["kind"] == before["kind"] == "sample" and after["source"] == before["source"],
                  f"{before['kind']} → {after['kind']}")
            check("종류에 맞는 입력 칸만 보임",
                  page.is_visible('#panel-input input[data-in-path="1"]')
                  and page.query_selector('#panel-input input[data-in-url="1"]') is None)

            # ---- 로컬 파일 적용
            page.fill('#panel-input input[data-in-path="1"]', str(SAMPLE / "ch3.mp4"))
            page.screenshot(path=str(OUT / "v103_input_before_apply.png"))
            page.click('#panel-input [data-in-apply="1"]')
            page.wait_for_function(
                "() => (document.querySelector('#in-msg-1')?.textContent || '').includes('적용됨')",
                timeout=20000)
            page.wait_for_function(
                "() => (document.querySelector('#panel-input [data-row=\"1\"] .in-cur')?.textContent || '').includes('ch3.mp4')",
                timeout=15000)
            st = state_ch(1)
            check("적용 후 서버 상태 갱신", st["kind"] == "file" and st["source"].endswith("ch3.mp4"),
                  f"{st['kind']} {st['source']}")
            check("적용 후 패널 소스명 즉시 갱신",
                  "ch3.mp4" in page.inner_text('#panel-input [data-row="1"] .in-cur'))
            check("적용 후 패널 배지(종류) 갱신",
                  "로컬 파일" in page.inner_text('#panel-input [data-row="1"] .in-h'))
            check("적용 후 멀티뷰어 소스 반영",
                  "ch3.mp4" in page.inner_text('#cell-1 .i-issue'))

            # ---- 테스트 영상으로 복귀(A4)
            page.select_option('#panel-input select[data-in-kind="1"]', "sample")
            page.click('#panel-input [data-in-apply="1"]')
            page.wait_for_function(
                "() => (document.querySelector('#panel-input [data-row=\"1\"] .in-cur')?.textContent || '').endsWith('ch1.mp4')",
                timeout=15000)
            st = state_ch(1)
            check("테스트 영상 복귀 → 기본 샘플", st["kind"] == "sample" and st["source"].endswith("ch1.mp4"),
                  st["source"])
            check("테스트 영상 복귀 → 이전 URL 남지 않음", st.get("origin", "") == "")

            # ---- URL 적용 → 상태 표시
            page.select_option('#panel-input select[data-in-kind="2"]', "url")
            page.fill('#panel-input input[data-in-url="2"]',
                      "https://example.com/live/index.m3u8")
            page.click('#panel-input [data-in-apply="2"]')
            page.wait_for_function(
                "() => (document.querySelector('#in-msg-2')?.textContent || '').includes('적용됨')",
                timeout=25000)
            time.sleep(2.0)
            st = state_ch(2)
            check("URL 적용 → 종류 url·소스 반영", st["kind"] == "url", st["source"][:60])
            check("URL 상태를 채널별로 표시(끊김/오류/수신 중)",
                  st["input_state"]["text"] in ("수신 중", "끊김", "오류", "연결 중"),
                  st["input_state"]["text"] + " " + str(st["input_state"]["detail"])[:60])

            # ---- 8채널 일괄(테스트 영상) 결과 집계
            page.click("#in-all-sample")
            page.wait_for_function(
                "() => (document.querySelector('#in-bulk-msg')?.textContent || '').includes('성공')",
                timeout=30000)
            bulk = page.inner_text("#in-bulk-msg")
            check("일괄 적용 결과 집계 표시", "성공 8건" in bulk, bulk)
            st = state_ch(2)
            check("일괄 적용 후 CH2도 테스트 영상", st["kind"] == "sample" and st["source"].endswith("ch2.mp4"))

            # ---- 포트 중복 경고(API로 배정 후 패널 경고 확인)
            post("/api/channels/1/input", {"kind": "decklink", "device": "DeckLink SDI (1)", "port_no": 1})
            post("/api/channels/2/input", {"kind": "decklink", "device": "DeckLink SDI (2)", "port_no": 1})
            page.evaluate("() => fetch('/api/state').then(r => r.json())")
            time.sleep(1.5)
            page.click('.dtab[data-panel="input"]')       # 패널 다시 그리기
            time.sleep(1.5)
            warn = page.inner_text("#in-port-warn")
            check("포트 중복 경고 표시", "포트 1" in warn and "CH1" in warn, warn)
            # 포트 배정을 원래대로 돌려놓는다(CH2 → 포트 2) 후 전체 파일 모드
            post("/api/channels/2/input", {"kind": "decklink", "device": "DeckLink SDI (2)",
                                           "port_no": 2})
            post("/api/input/mode", {"mode": "file"})
            time.sleep(2.0)

            # ---- 화면(멀티뷰어·계통도) 반영 스크린샷
            page.click("#drawer-close")
            time.sleep(1.0)
            page.screenshot(path=str(OUT / "v103_multiview.png"))
            issue = page.inner_text('#cell-1 .i-issue')
            check("멀티뷰어가 적용 결과를 보여 줌", "ch1.mp4" in issue, issue)

            page.click('#view-tabs .tab[data-view="diagram"]')
            time.sleep(1.5)
            paths = page.eval_on_selector_all("#links path", "els => els.length")
            check("계통도 화살표 렌더", paths >= 8, f"paths={paths}")
            page.screenshot(path=str(OUT / "v103_diagram.png"))
            page.click('#view-tabs .tab[data-view="multiview"]')

            # ---- 입력 패널 최종 스크린샷(종류별 칸 모양)
            page.click("#btn-settings")
            page.click('.dtab[data-panel="input"]')
            time.sleep(2.0)
            page.select_option('#panel-input select[data-in-kind="1"]', "file")
            page.fill('#panel-input input[data-in-path="1"]', "/Users/me/SDI/ch1.mp4")
            page.select_option('#panel-input select[data-in-kind="2"]', "url")
            page.fill('#panel-input input[data-in-url="2"]',
                      "https://www.youtube.com/watch?v=live123")
            page.mouse.wheel(0, 120)
            time.sleep(0.6)
            page.screenshot(path=str(OUT / "v103_input_panel.png"))
            page.mouse.wheel(0, 420)
            time.sleep(0.4)
            page.screenshot(path=str(OUT / "v103_input_kinds.png"))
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
    print("스크린샷:", ", ".join(str(p) for p in sorted(OUT.glob("v103_*.png"))))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
