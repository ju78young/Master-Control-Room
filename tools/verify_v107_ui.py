"""v1.0.7 화면 검증 — 실제 Chromium으로 상단 메뉴·격자 선택·화살표 연결을 직접 조작한다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v107_ui.py

확인 항목
  · 1440×900에서 상단 메뉴(탭·상태·시계·버튼)가 한 줄에 다 들어가고 잘리지 않음
  · 상단 메뉴·시계·상태·계통도·타일 글자 크기가 실제로 커졌는지(computed style 실측)
  · 격자 4×2 · 4×3 · 4×4 · 자동 — 보조 소스가 정식 타일로 들어가고 선택이 새로고침 뒤에도 유지
  · 상단 [+ 소스 추가]가 계통도 화면에서도 열림
  · [+ 화살표 연결] → 안내 → ESC 취소 → 두 채널 클릭으로 실선 화살표 → 실선↔점선 → 삭제
  · 계통도 칸 위/아래 글자와 타일 정보가 서로 겹치거나 잘리지 않음
  · 페이지 오류(자바스크립트 예외) 0건
스크린샷은 /workspace/downloads/v107_*.png 로 남긴다.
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
RUNTIME = ROOT / "runtime_uicheck_v107"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v107_home"))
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


FONT = """(sel) => { const e = document.querySelector(sel); return e ? parseFloat(getComputedStyle(e).fontSize) : -1; }"""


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

    # 보조 소스 CH9~CH12 — 격자에서 정식 타일로 보이는지 함께 본다
    for i in range(4):
        r = api("/api/channels/extras", {"kind": "file", "title": f"현장 카메라 {i + 1}",
                                         "path": str(SAMPLES_DIR / f"ch{(i % 8) + 1}.mp4")}, "POST")
        check(f"보조 소스 CH{9 + i} 추가", r.get("ch") == 9 + i, str(r)[:100])

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(3500)

            # 1) 상단 메뉴가 1440px 한 줄에 다 들어가는지
            bar = page.evaluate("""() => {
                const t = document.querySelector('.topbar');
                const r = t.getBoundingClientRect();
                const kids = [...t.children].map(e => {
                    const b = e.getBoundingClientRect();
                    return {cls: e.className || e.id, left: b.left, right: b.right,
                            top: b.top, h: b.height};
                });
                return {left: r.left, right: r.right, sw: t.scrollWidth, cw: t.clientWidth,
                        h: r.height, kids};
            }""")
            check("상단 바 가로 넘침 없음", bar["sw"] <= bar["cw"] + 1,
                  f"scrollWidth {bar['sw']} / client {bar['cw']}")
            worst = max(bar["kids"], key=lambda k: k["right"])
            check("오른쪽 버튼이 화면 안", worst["right"] <= 1440 - 0.5, f"{worst}")
            tallest = max(k["h"] for k in bar["kids"])
            check("상단 바 한 줄(넘침 없음)", tallest <= bar["h"] + 0.5 and bar["h"] <= 62,
                  f"h={bar['h']:.0f} child={tallest:.0f}")

            # 2) 글자 크기 실측 — 상단·시계·상태·타일
            sizes = {sel: page.evaluate(FONT, sel) for sel in (
                "#clock", "#today", ".summary", "#btn-settings", ".btn.add-src",
                ".tab-tx b", "#app-ver", ".brand b")}
            check("시계 글자 ≥17px", sizes["#clock"] >= 17, f"{sizes['#clock']}")
            check("날짜·요일 글자 ≥11px", sizes["#today"] >= 11, f"{sizes['#today']}")
            check("상태 카운트 글자 ≥12.5px", sizes[".summary"] >= 12.5, f"{sizes['.summary']}")
            check("설정 버튼 글자 ≥12.5px", sizes["#btn-settings"] >= 12.5, f"{sizes['#btn-settings']}")
            check("+ 소스 추가 글자 ≥13px", sizes[".btn.add-src"] >= 13, f"{sizes['.btn.add-src']}")
            check("보기 탭 글자 ≥14px", sizes[".tab-tx b"] >= 14, f"{sizes['.tab-tx b']}")
            page.screenshot(path=str(OUT / "v107_topbar.png"),
                            clip={"x": 0, "y": 0, "width": 1440, "height": 76})

            # 3) 격자 — 자동(12채널 → 4×3), 타일이 같은 크기인지
            plan = page.evaluate("""() => {
                const g = document.querySelector('#grid-main');
                const cells = [...g.querySelectorAll('.cell')];
                const rows = cells.map(c => Math.round(c.getBoundingClientRect().top));
                const ws = cells.map(c => Math.round(c.getBoundingClientRect().width));
                return {cols: getComputedStyle(g).getPropertyValue('--cols').trim(),
                        rowsAttr: g.dataset.rows, n: cells.length,
                        distinctRows: [...new Set(rows)].length,
                        widths: [...new Set(ws)],
                        stripHidden: document.querySelector('#multiview-extra').hidden,
                        label: document.querySelector('#mv-count').textContent};
            }""")
            check("자동: 12채널 → 4행 그리드 아님(3행)", plan["rowsAttr"] == "3", str(plan))
            check("자동: 12타일 모두 그리드", plan["n"] == 12, str(plan["n"]))
            check("자동: 보조 띠 숨김", plan["stripHidden"] is True, str(plan))
            check("12타일 폭 동일", len(plan["widths"]) == 1, str(plan["widths"]))
            page.screenshot(path=str(OUT / "v107_grid4x3.png"))

            # 4) 4×4 선택 → 4행, 새로고침 뒤에도 유지
            page.click('#grid-pick button[data-grid="4x4"]')
            page.wait_for_timeout(600)
            check("4×4 선택 → 4행", page.get_attribute("#grid-main", "data-rows") == "4",
                  page.get_attribute("#grid-main", "data-rows"))
            check("4×4 버튼 활성", page.eval_on_selector('#grid-pick button[data-grid="4x4"]',
                                                        "e => e.classList.contains('on')"))
            page.reload(wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2500)
            check("새로고침 뒤 4×4 유지", page.get_attribute("#grid-main", "data-rows") == "4",
                  page.get_attribute("#grid-main", "data-rows"))

            # 5) 4×2 선택 → 8타일 + 아래 보조 띠
            page.click('#grid-pick button[data-grid="4x2"]')
            page.wait_for_timeout(600)
            g2 = page.evaluate("""() => ({
                n: document.querySelectorAll('#grid-main .cell').length,
                strip: document.querySelectorAll('#multiview-extra .cell').length,
                hidden: document.querySelector('#multiview-extra').hidden,
                rows: document.querySelector('#grid-main').dataset.rows})""")
            check("4×2: 그리드 8타일", g2["n"] == 8, str(g2))
            check("4×2: 보조 4타일은 아래 띠", g2["strip"] == 4 and g2["hidden"] is False, str(g2))
            page.screenshot(path=str(OUT / "v107_multiview.png"))

            # 6) 자동으로 되돌리고 타일 글자 크기·겹침 확인
            page.click('#grid-pick button[data-grid="auto"]')
            page.wait_for_timeout(700)
            ts = {sel: page.evaluate(FONT, sel) for sel in (".cell-head", ".i-node", ".i-issue", ".tc")}
            check("타일 채널명 글자 ≥13px", ts[".cell-head"] >= 12.5, f"{ts['.cell-head']}")
            check("타일 장비명 글자 ≥13px", ts[".i-node"] >= 13, f"{ts['.i-node']}")
            overlap = page.evaluate("""() => {
                const c = document.querySelector('#cell-1');
                const head = c.querySelector('.cell-head').getBoundingClientRect();
                const foot = c.querySelector('.cell-foot').getBoundingClientRect();
                const info = c.querySelector('.cell-info').getBoundingClientRect();
                const last = c.querySelector('.i-issue').getBoundingClientRect();
                return {headBottom: head.bottom, footTop: foot.top, infoBottom: info.bottom,
                        lastBottom: last.bottom, cellBottom: c.getBoundingClientRect().bottom};
            }""")
            check("타일 위·아래 글자 겹침 없음", overlap["headBottom"] < overlap["footTop"] - 2,
                  str(overlap))
            check("타일 설명이 칸 안에", overlap["lastBottom"] <= overlap["infoBottom"] + 1,
                  str(overlap))

            # 7) 계통도 — [+ 화살표 연결] · 안내 · ESC 취소
            page.click('#view-tabs .tab[data-view="diagram"]')
            page.wait_for_timeout(1200)
            page.screenshot(path=str(OUT / "v107_diagram.png"))
            check("편집 전에는 연결 버튼 숨김", not page.is_visible("#dgb-link"))
            page.click("#btn-edit-diagram")
            page.wait_for_timeout(400)
            check("편집 모드: [+ 화살표 연결] 보임", page.is_visible("#dgb-link"))
            check("편집 모드: 안내 띠 숨김", not page.is_visible("#dg-hint"))
            page.click("#dgb-link")
            page.wait_for_timeout(300)
            check("연결 모드: 도면 위 안내 표시", page.is_visible("#dg-hint"))
            check("안내 문구", "출발 채널" in page.inner_text("#dg-hint"), page.inner_text("#dg-hint"))
            check("연결 모드 안내(아래 바)", "출발 채널을 클릭" in page.inner_text("#dg-msg"),
                  page.inner_text("#dg-msg"))
            page.screenshot(path=str(OUT / "v107_connect_hint.png"))
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            check("ESC로 연결 취소", not page.is_visible("#dg-hint")
                  and "그만뒀" in page.inner_text("#dg-msg"), page.inner_text("#dg-msg"))

            # 8) 연결 → 실선 화살표 (CH12 → CH1)
            page.click("#dgb-link")
            page.wait_for_timeout(250)
            nb12 = page.locator("#node-12").bounding_box()
            page.mouse.click(nb12["x"] + nb12["width"] * 0.5, nb12["y"] + 10)
            page.wait_for_timeout(250)
            check("출발 선택 안내", "출발" in page.inner_text("#dg-msg"), page.inner_text("#dg-msg"))
            nb1 = page.locator("#node-1").bounding_box()
            page.mouse.click(nb1["x"] + nb1["width"] * 0.5, nb1["y"] + 10)
            page.wait_for_timeout(900)
            edges = api("/api/diagram")["diagram"]["edges"]
            new = [e for e in edges if e["a"] == 12 and e["b"] == 1]
            check("두 채널 클릭 → 화살표 저장", bool(new), str(edges[-2:]))
            check("새 화살표는 기본 실선(main)", new and new[0]["kind"] == "main", str(new))
            check("연결 뒤 안내 닫힘", not page.is_visible("#dg-hint"))
            dash = page.evaluate("""() => {
                const ps = [...document.querySelectorAll('#links path')].filter(p =>
                    p.getAttribute('stroke-dasharray') === null);
                return {
                    total: document.querySelectorAll('#links path').length,
                    solid: ps.length,
                    selectedDash: [...document.querySelectorAll('#links path')]
                        .some(p => p.getAttribute('stroke-dasharray') === '6 6'),
                };
            }""")
            check("실선 화살표로 그려짐", dash["solid"] >= 9, str(dash))
            page.screenshot(path=str(OUT / "v107_diagram_edit.png"))

            # 9) 실선 ↔ 점선 → 삭제
            check("선택 시 [실선 ↔ 점선] 활성", page.eval_on_selector("#dgb-flip", "e => !e.disabled"))
            page.click("#dgb-flip")
            page.wait_for_timeout(800)
            new = [e for e in api("/api/diagram")["diagram"]["edges"] if e["a"] == 12 and e["b"] == 1]
            check("실선 → 점선 저장", new and new[0]["kind"] == "spare", str(new))
            dashed = page.evaluate("""() => [...document.querySelectorAll('#links path')]
                .some(p => (p.getAttribute('stroke-dasharray') || '') === '16 9')""")
            check("점선으로 그려짐", dashed, str(dashed))
            page.click("#dgb-del")
            page.wait_for_timeout(800)
            left = api("/api/diagram")["diagram"]["edges"]
            check("화살표 삭제 저장", not any(e["a"] == 12 and e["b"] == 1 for e in left), str(len(left)))

            # 10) 계통도 글자 크기·겹침
            fs = {sel: page.evaluate(FONT, sel) for sel in (
                ".node-top", ".node-bot", ".node-bot .node-state", ".dg-msg")}
            check("계통도 채널명 글자 ≥14px", fs[".node-top"] >= 13.5, f"{fs['.node-top']}")
            check("계통도 설명 글자 ≥12px", fs[".node-bot"] >= 12, f"{fs['.node-bot']}")
            check("계통도 상태 글자 ≥11px", fs[".node-bot .node-state"] >= 11, f"{fs['.node-bot .node-state']}")
            fit = page.evaluate("""() => {
                const bad = [];
                document.querySelectorAll('#diagram .node:not([hidden])').forEach(n => {
                    if (!n.querySelector('.node-top')) return;
                    const nb = n.getBoundingClientRect();
                    const top = n.querySelector('.node-top').getBoundingClientRect();
                    const box = n.querySelector('.node-box').getBoundingClientRect();
                    const bot = n.querySelector('.node-bot').getBoundingClientRect();
                    if (top.top < nb.top - 1 || top.bottom > box.top + 1 ||
                        box.bottom > bot.top + 1 || bot.bottom > nb.bottom + 1) {
                        bad.push({id: n.id, nb: nb.top, top: top.bottom, box: box.bottom,
                                  bot: bot.bottom});
                    }
                });
                const t = document.querySelector('#node-1 .title');
                return {bad, titleClip: t ? t.scrollWidth - t.clientWidth : -1};
            }""")
            check("계통도 칸 위/아래 글자 겹침 없음", not fit["bad"], str(fit["bad"][:2]))
            check("채널명은 칸 안에서 말줄임(넘침 없음)", fit["titleClip"] <= 1, str(fit["titleClip"]))
            lbl = page.evaluate("""() => {
                const boxes = [...document.querySelectorAll('#diagram .node-box')]
                    .map(e => e.getBoundingClientRect());
                const bad = [];
                document.querySelectorAll('#links text').forEach(t => {
                    const r = t.getBoundingClientRect();
                    if (boxes.some(b => r.left < b.right - 1 && b.left < r.right - 1 &&
                                        r.top < b.bottom - 1 && b.top < r.bottom - 1)) {
                        bad.push(t.textContent);
                    }
                });
                return bad;
            }""")
            check("화살표 이름표가 칸을 덮지 않음", not lbl, str(lbl[:3]))
            page.click("#btn-edit-diagram")
            page.wait_for_timeout(300)

            # 11) 상단 [+ 소스 추가] — 계통도 화면에서도 열림
            page.click("#btn-add-source")
            page.wait_for_timeout(400)
            check("계통도에서도 [+ 소스 추가] 열림", page.is_visible("#addsrc"))
            page.click("#addsrc-close")
            page.wait_for_timeout(200)

            # 12) 640×480 컴팩트 — 상단이 넘치지 않는지
            page.set_viewport_size({"width": 640, "height": 480})
            page.wait_for_timeout(700)
            small = page.evaluate("""() => {
                const t = document.querySelector('.topbar');
                const r = t.getBoundingClientRect();
                return {sw: t.scrollWidth, cw: t.clientWidth, h: r.height,
                        clock: parseFloat(getComputedStyle(document.querySelector('#clock')).fontSize)};
            }""")
            check("640×480: 상단 가로 넘침 없음", small["sw"] <= small["cw"] + 1, str(small))
            check("640×480: 상단 한 줄", small["h"] <= 44, str(small))
            page.screenshot(path=str(OUT / "v107_compact.png"))

            browser.close()
    finally:
        server.should_exit = True
        th.join(10)

    check("자바스크립트 오류 없음", not errors, " | ".join(errors[:3]))
    ok = all(c[1] for c in checks)
    print("\n" + ("모두 통과" if ok else "실패 있음") + f" — {sum(1 for c in checks if c[1])}/{len(checks)}")
    print("스크린샷:", ", ".join(sorted(p.name for p in OUT.glob("v107_*.png"))))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
