"""v1.1.16 UI 검증 — 멀티뷰어 레이아웃 15종(4×3 포함) 화면 배치와 선택 UI.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \\
      python3 tools/verify_v1116_ui.py

확인 항목
  · 상단·설정의 레이아웃 목록이 15종(균등 6 · 대형 강조 6 · PGM 3)이고 4×3(12채널)이 있다
  · 각 템플릿을 고르면 타일이 겹치지 않고 격자를 꽉 채운다(화면 좌표로 확인)
  · 4×3에서 8채널이 8칸에 들어가고 보조 소스 띠가 숨는다
  · PGM 대형 템플릿에서 PGM 타일이 2×2로 커진다
  · 설정 카드에 미니 미리보기 그림이 보인다
  · 페이지 자바스크립트 오류 0건

스크린샷: downloads/v1116_layouts.png, downloads/v1116_layout_4x3.png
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
RUNTIME = ROOT / "runtime_uicheck_v1116"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v1116_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor import layouts  # noqa: E402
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
    with urllib.request.urlopen(req, timeout=15) as r:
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


GEOM_JS = """
() => {
  const g = document.querySelector('#grid-main');
  const gr = g.getBoundingClientRect();
  const cells = Array.from(g.querySelectorAll('.cell:not(.empty)')).map(el => {
    const r = el.getBoundingClientRect();
    return {id: el.id, x: Math.round(r.x - gr.x), y: Math.round(r.y - gr.y),
            w: Math.round(r.width), h: Math.round(r.height)};
  });
  const empty = Array.from(g.querySelectorAll('.cell.empty')).map(el => {
    const r = el.getBoundingClientRect();
    return {slot: el.dataset.slot, x: Math.round(r.x - gr.x), y: Math.round(r.y - gr.y),
            w: Math.round(r.width), h: Math.round(r.height)};
  });
  return {grid: {w: Math.round(gr.width), h: Math.round(gr.height)}, cells, empty,
          cols: getComputedStyle(g).gridTemplateColumns.split(' ').length,
          rows: getComputedStyle(g).gridTemplateRows.split(' ').length,
          label: document.querySelector('#mv-count').textContent,
          stripHidden: document.querySelector('#multiview-extra').hidden,
          selectValue: document.querySelector('#layout-select').value};
}
"""


def overlap(a: dict, b: dict) -> bool:
    return not (a["x"] + a["w"] <= b["x"] + 1 or b["x"] + b["w"] <= a["x"] + 1
                or a["y"] + a["h"] <= b["y"] + 1 or b["y"] + b["h"] <= a["y"] + 1)


def choose_layout(page, key: str) -> dict:
    page.select_option("#layout-select", key)
    page.wait_for_timeout(700)
    return page.evaluate(GEOM_JS)


def main() -> int:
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
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=40000)
            page.wait_for_timeout(2500)

            check("상단 버전", page.inner_text("#app-ver").strip() == f"v{VERSION}",
                  page.inner_text("#app-ver"))

            # ---- 선택 목록: 15종 + 3묶음 + 4×3
            opts = page.eval_on_selector_all(
                "#layout-select option", "els => els.map(e => [e.value, e.textContent])")
            groups = page.eval_on_selector_all(
                "#layout-select optgroup", "els => els.map(e => e.label)")
            check("선택지 15개", len(opts) == 15, str(len(opts)))
            check("묶음 3개(균등·대형·PGM)",
                  groups == [layouts.GROUP_LABELS[g] for g in
                             (layouts.GROUP_EVEN, layouts.GROUP_ASYM, layouts.GROUP_PGM)],
                  str(groups))
            keys = [o[0] for o in opts]
            check("4×3 선택지 있음", "even-4x3" in keys, str(keys))
            check("4×3 이름에 12채널 표시",
                  any("4×3" in o[1] and "12" in o[1] for o in opts if o[0] == "even-4x3"),
                  str([o for o in opts if o[0] == "even-4x3"]))
            check("미니 미리보기(현재 레이아웃) 그림", page.eval_on_selector(
                "#layout-mini", "e => e.querySelectorAll('.lv-mini i').length") > 0,
                str(page.eval_on_selector("#layout-mini", "e => e.innerHTML.length")))

            # ---- 모든 템플릿: 겹침 없음·격자 안에 있음·라벨 일치
            bad: list[str] = []
            for key in layouts.LAYOUT_ORDER:
                geo = choose_layout(page, key)
                cells = geo["cells"]
                lay = layouts.LAYOUTS[key]
                want = min(8, len(lay["tiles"]))
                if len(cells) != want:
                    bad.append(f"{key}: 타일 {len(cells)}개(기대 {want})")
                if len(geo["empty"]) != len(lay["tiles"]) - want:
                    bad.append(f"{key}: 빈 칸 {len(geo['empty'])}개"
                               f"(기대 {len(lay['tiles']) - want})")
                for i, a in enumerate(cells):
                    if a["x"] < -1 or a["y"] < -1 or a["x"] + a["w"] > geo["grid"]["w"] + 2 \
                            or a["y"] + a["h"] > geo["grid"]["h"] + 2:
                        bad.append(f"{key}: {a['id']}가 격자 밖")
                    for b in cells[i + 1:]:
                        if overlap(a, b):
                            bad.append(f"{key}: {a['id']}↔{b['id']} 겹침")
                if geo["selectValue"] != key:
                    bad.append(f"{key}: 선택값 {geo['selectValue']}")
                if lay["label"] not in geo["label"]:
                    bad.append(f"{key}: 라벨 '{geo['label']}'")
            check("15종 배치 — 겹침·격자 밖 없음", not bad, " / ".join(bad[:4]))

            # ---- 4×3: 8채널이 8칸에, 보조 띠 숨김, 칸 크기 균등
            geo = choose_layout(page, "even-4x3")
            check("4×3 — 격자 4열×3행", (geo["cols"], geo["rows"]) == (4, 3),
                  f"{geo['cols']}×{geo['rows']}")
            check("4×3 — 8채널 타일", len(geo["cells"]) == 8, str(len(geo["cells"])))
            check("4×3 — 보조 띠 숨김", geo["stripHidden"] is True, str(geo["stripHidden"]))
            check("4×3 — 남는 4칸은 빈 칸으로 표시", len(geo["empty"]) == 4,
                  str(len(geo["empty"])))
            ws = {c["w"] for c in geo["cells"]}
            hs = {c["h"] for c in geo["cells"]}
            check("4×3 — 타일 크기 균등", len(ws) == 1 and len(hs) == 1, f"{ws} {hs}")
            page.screenshot(path=str(OUT / "v1116_layout_4x3.png"))

            # ---- 대형 강조: 메인 타일이 작은 타일보다 크다
            geo = choose_layout(page, "mv-1plus7")
            big = max(geo["cells"], key=lambda c: c["w"] * c["h"])
            small = min(geo["cells"], key=lambda c: c["w"] * c["h"])
            check("1+7 — 큰 화면이 작은 것의 3배 이상",
                  big["w"] * big["h"] > small["w"] * small["h"] * 3,
                  f"{big['id']} {big['w']}×{big['h']} vs {small['id']} {small['w']}×{small['h']}")

            # ---- PGM 대형: PGM(CH1)이 가장 큰 타일
            geo = choose_layout(page, "pgm-center")
            big = max(geo["cells"], key=lambda c: c["w"] * c["h"])
            check("PGM 대형 중앙 — PGM(CH1)이 가장 큰 타일", big["id"] == "cell-1", big["id"])
            page.screenshot(path=str(OUT / "v1116_layouts.png"))

            # ---- 설정 카드 15장 + 미니 그림
            page.click("#btn-settings")
            page.wait_for_selector("#layout-wrap .lv-card", timeout=10000)
            cards = page.eval_on_selector_all("#layout-wrap .lv-card",
                                              "els => els.map(e => e.dataset.layout)")
            check("설정 카드 15장", len(cards) == 15, str(len(cards)))
            mins = page.eval_on_selector_all("#layout-wrap .lv-mini",
                                             "els => els.map(e => e.children.length)")
            check("카드마다 미니 그림", len(mins) == 15 and all(n > 0 for n in mins), str(mins[:5]))
            page.screenshot(path=str(OUT / "v1116_settings_cards.png"))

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
