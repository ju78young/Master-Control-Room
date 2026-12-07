"""v1.0.6 화면 검증 — 실제 Chromium으로 계통도 편집 모드를 직접 조작한다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v106_ui.py

확인 항목
  · 계통도 기본 배치(8채널 + 보조 소스 CH9 입력 띠)와 화살표 8개
  · [계통도 편집] → 네모칸 끌어 옮기기 · 우하단 손잡이로 크기 조절 · 화살표 잇기
  · 화살표 클릭 → 주/예비 전환 → 삭제 → 다시 잇기 · /api/diagram 저장값 대조
  · 새로고침(F5) 후 위치·크기·화살표 유지 → [기본값 복원]으로 원래 배치
  · 편집을 끝내고 네모칸 클릭 → 확대 모달(일반 감시 모드 유지)
  · 페이지 오류(자바스크립트 예외) 0건
스크린샷은 /workspace/downloads/v106_*.png 로 남긴다.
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
RUNTIME = ROOT / "runtime_uicheck_v106"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v106_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

import uvicorn  # noqa: E402
from sdi_monitor import diagram  # noqa: E402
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


def api(path: str, body: dict | None = None, method: str = "GET") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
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
    time.sleep(6)

    # 보조 소스 CH9 — 계통도 입력 띠에 놓이는지 함께 본다
    r = api("/api/channels/extras", {"kind": "file", "title": "현장 카메라",
                                     "path": str(SAMPLES_DIR / "ch1.mp4")}, "POST")
    check("보조 소스 CH9 추가", r.get("ch") == 9, str(r)[:120])

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(3500)

            # 1) 계통도 기본 배치
            page.click('#view-tabs .tab[data-view="diagram"]')
            page.wait_for_timeout(1200)
            nodes = page.eval_on_selector_all("#diagram .node", "e => e.length")
            check("계통도 노드 9개(8채널+CH9)", nodes == 9, str(nodes))
            d0 = api("/api/diagram")["diagram"]
            check("기본 배치(custom=false)", d0["custom"] is False)
            check("기본 화살표 8개", len(d0["edges"]) == 8, str(len(d0["edges"])))
            check("화살표 그려짐", page.eval_on_selector_all("#links path", "e => e.length") > 0)
            n1 = page.locator("#node-1").bounding_box()
            n9 = page.locator("#node-9").bounding_box()
            check("CH9은 주 계통 아래 입력 띠", n9["y"] > n1["y"] + n1["height"] * 0.6,
                  f"CH1 y={n1['y']:.0f} CH9 y={n9['y']:.0f}")

            # 2) 편집 모드 — 손잡이 표시
            page.click("#btn-edit-diagram")
            page.wait_for_timeout(400)
            check("편집 모드 켜짐", page.eval_on_selector("#diagram", "e => e.classList.contains('editing')"))
            check("크기 손잡이 표시", page.is_visible("#node-1 .node-resize"))
            check("편집 버튼 문구 변경", page.inner_text("#btn-edit-diagram").strip() == "편집 끝내기",
                  page.inner_text("#btn-edit-diagram"))

            # 3) 화살표 클릭 → 주/예비 전환 → 되돌리기
            pt = page.evaluate("""() => {
                const el = document.querySelector('#links .edge-hit');
                const svg = document.querySelector('#links');
                const r = svg.getBoundingClientRect();
                const p = el.getPointAtLength(el.getTotalLength() * 0.5);
                return {x: r.left + p.x, y: r.top + p.y};
            }""")
            page.mouse.click(pt["x"], pt["y"])
            page.wait_for_timeout(350)
            check("화살표 클릭 선택", page.inner_text("#dg-msg").strip().startswith("화살표"),
                  page.inner_text("#dg-msg"))
            check("선택 시 [주↔예비] 활성", page.eval_on_selector("#dgb-flip", "e => !e.disabled"))
            page.click("#dgb-flip")
            page.wait_for_timeout(700)
            kinds = [e["kind"] for e in api("/api/diagram")["diagram"]["edges"]]
            check("주↔예비 전환 저장", "spare" in kinds, str(kinds))
            page.click("#dgb-flip")
            page.wait_for_timeout(700)

            # 4) 노드 끌어 옮기기 — CH1을 왼쪽 아래 입력 자리로
            b1 = page.locator("#node-1").bounding_box()
            page.mouse.move(b1["x"] + b1["width"] * 0.5, b1["y"] + 12)
            page.mouse.down()
            page.mouse.move(b1["x"] + b1["width"] * 0.5, b1["y"] + 12 + 170, steps=14)
            page.mouse.up()
            page.wait_for_timeout(900)
            d1 = api("/api/diagram")["diagram"]["nodes"]["1"]
            check("노드 이동 저장", d1["y"] > 0.15, f"y={d1['y']}")
            moved = page.locator("#node-1").bounding_box()
            check("노드가 화면에서도 이동", moved["y"] > b1["y"] + 100,
                  f"{b1['y']:.0f} → {moved['y']:.0f}")

            # 5) 크기 조절 — CH2 우하단 손잡이로 확대
            n2 = api("/api/diagram")["diagram"]["nodes"]["2"]
            h = page.locator("#node-2 .node-resize").bounding_box()
            page.mouse.move(h["x"] + h["width"] / 2, h["y"] + h["height"] / 2)
            page.mouse.down()
            page.mouse.move(h["x"] + h["width"] / 2 + 70, h["y"] + h["height"] / 2 + 45, steps=12)
            page.mouse.up()
            page.wait_for_timeout(900)
            n2b = api("/api/diagram")["diagram"]["nodes"]["2"]
            check("크기 조절 저장(w)", n2b["w"] > n2["w"] + 0.02, f"{n2['w']:.3f} → {n2b['w']:.3f}")
            check("크기 조절 저장(h)", n2b["h"] > n2["h"] + 0.01, f"{n2['h']:.3f} → {n2b['h']:.3f}")
            shown_w = page.evaluate("""() => {
                const n = document.querySelector('#node-2'), c = document.querySelector('#dg-canvas');
                return n.getBoundingClientRect().width / c.getBoundingClientRect().width;
            }""")
            check("크기 조절 화면 반영", abs(shown_w - n2b["w"]) < 0.02,
                  f"{shown_w:.3f} vs {n2b['w']:.3f}")

            # 6) 화살표 잇기 — CH9 → CH1 (v1.0.7부터 새 화살표는 실선(main)으로 생기고,
            #    선택 상태에서 [실선 ↔ 점선]으로 주/예비를 바꾼다)
            page.click("#dgb-link")
            page.wait_for_timeout(300)
            nb = page.locator("#node-9").bounding_box()
            page.mouse.click(nb["x"] + nb["width"] * 0.5, nb["y"] + 10)
            page.wait_for_timeout(250)
            check("출발 채널 선택 안내", "CH9" in page.inner_text("#dg-msg"), page.inner_text("#dg-msg"))
            nb1 = page.locator("#node-1").bounding_box()
            page.mouse.click(nb1["x"] + nb1["width"] * 0.5, nb1["y"] + 10)
            page.wait_for_timeout(900)
            ds = api("/api/diagram")["diagram"]["edges"]
            check("화살표 추가 저장", any(e["a"] == 9 and e["b"] == 1 and e["kind"] == "main" for e in ds),
                  str(ds)[:160])
            check("화살표 9개", len(ds) == 9, str(len(ds)))
            page.click("#dgb-flip")          # 새 화살표를 점선(예비)으로
            page.wait_for_timeout(700)
            check("새 화살표를 점선(예비)으로",
                  any(e["a"] == 9 and e["b"] == 1 and e["kind"] == "spare"
                      for e in api("/api/diagram")["diagram"]["edges"]))
            page.screenshot(path=str(OUT / "v106_diagram_edit.png"))

            # 7) 화살표 삭제 — CH9→CH1 선택 상태에서
            page.click("#dgb-del")
            page.wait_for_timeout(800)
            ds = api("/api/diagram")["diagram"]["edges"]
            check("화살표 삭제 저장", len(ds) == 8 and not any(e["a"] == 9 for e in ds), str(len(ds)))
            # 다시 잇기(주 MAIN) — 새 화살표는 다시 실선으로 생긴다
            page.click("#dgb-link")
            page.wait_for_timeout(250)
            nb = page.locator("#node-9").bounding_box()
            page.mouse.click(nb["x"] + nb["width"] * 0.5, nb["y"] + 10)
            page.wait_for_timeout(200)
            nb1 = page.locator("#node-1").bounding_box()
            page.mouse.click(nb1["x"] + nb1["width"] * 0.5, nb1["y"] + 10)
            page.wait_for_timeout(800)
            check("다시 잇기(주)", any(e["a"] == 9 and e["kind"] == "main"
                                      for e in api("/api/diagram")["diagram"]["edges"]))

            # 8) 새로고침 후 유지
            before = api("/api/diagram")["diagram"]
            page.reload(wait_until="load")
            page.wait_for_selector("#node-1 .node-box", state="attached", timeout=30000)
            page.wait_for_timeout(2500)
            if page.evaluate("() => document.querySelector('#diagram').hidden"):
                page.click('#view-tabs .tab[data-view="diagram"]')
                page.wait_for_timeout(1000)
            after = api("/api/diagram")["diagram"]
            check("새로고침 후 저장값 유지", after["nodes"]["1"] == before["nodes"]["1"]
                  and after["nodes"]["2"] == before["nodes"]["2"], f"{after['nodes']['1']}")
            box2 = page.evaluate("""() => {
                const n = document.querySelector('#node-2'), c = document.querySelector('#dg-canvas');
                const a = n.getBoundingClientRect(), b = c.getBoundingClientRect();
                return {w: a.width / b.width, h: a.height / b.height,
                        x: (a.left - b.left) / b.width, y: (a.top - b.top) / b.height};
            }""")
            check("새로고침 후 크기 그대로", abs(box2["w"] - before["nodes"]["2"]["w"]) < 0.02,
                  f"{box2['w']:.3f} vs {before['nodes']['2']['w']:.3f}")
            check("새로고침 후 위치 그대로", abs(box2["y"] - before["nodes"]["2"]["y"]) < 0.02,
                  f"{box2['y']:.3f} vs {before['nodes']['2']['y']:.3f}")
            check("새로고침 후 화살표 9개", len(after["edges"]) == 9, str(len(after["edges"])))
            page.screenshot(path=str(OUT / "v106_diagram_saved.png"))

            # 9) 기본값 복원
            page.on("dialog", lambda d: d.accept())
            page.click("#btn-diagram-reset")
            page.wait_for_timeout(1200)
            back = api("/api/diagram")["diagram"]
            check("기본값 복원(custom=false)", back["custom"] is False)
            check("기본값 복원(화살표 8개)", len(back["edges"]) == 8, str(len(back["edges"])))
            check("기본값 복원(위치)", abs(back["nodes"]["1"]["y"]) < 0.02, str(back["nodes"]["1"]))
            dflt = diagram.default_nodes(list(range(1, 10)))
            check("기본값 복원(크기)", abs(back["nodes"]["2"]["w"] - dflt["2"]["w"]) < 1e-6)
            page.screenshot(path=str(OUT / "v106_diagram_reset.png"))

            # 10) 편집 끝 → 일반 감시 모드 클릭 확대
            if page.eval_on_selector("#diagram", "e => e.classList.contains('editing')"):
                page.click("#btn-edit-diagram")
                page.wait_for_timeout(300)
            nb1 = page.locator("#node-1").bounding_box()
            page.mouse.click(nb1["x"] + nb1["width"] * 0.5, nb1["y"] + nb1["height"] * 0.5)
            page.wait_for_timeout(1200)
            check("일반 모드: 노드 클릭 → 확대 모달", page.is_visible("#zoom-canvas"))
            page.click("#modal-close")

            # 11) 보조 소스 없는 8채널 기본 배치(두 줄이 화면을 채우는지)
            api("/api/channels/9", None, "DELETE")
            page.reload(wait_until="load")
            page.wait_for_selector("#node-1 .node-box", state="attached", timeout=30000)
            page.wait_for_timeout(1500)
            check("보조 소스 삭제 후 8채널", page.eval_on_selector_all("#diagram .node", "e => e.length") == 8)
            page.screenshot(path=str(OUT / "v106_diagram_8ch.png"))

            browser.close()
    finally:
        server.should_exit = True
        th.join(10)

    check("자바스크립트 오류 없음", not errors, " | ".join(errors[:3]))
    ok = all(c[1] for c in checks)
    print("\n" + ("모두 통과" if ok else "실패 있음") + f" — {sum(1 for c in checks if c[1])}/{len(checks)}")
    print("스크린샷:", ", ".join(sorted(p.name for p in OUT.glob("v106_*.png"))))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
