#!/usr/bin/env python3
"""화면 검증용 스크린샷 생성 — 서버를 띄우고 Playwright로 3가지 뷰포트를 찍는다.

    LD_LIBRARY_PATH=/workspace/.pwlibs/root/usr/lib/x86_64-linux-gnu python3 tools/shots.py
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import requests
import uvicorn
from playwright.sync_api import sync_playwright

import shutil
import sys

ROOT = Path(__file__).resolve().parent.parent
# 시연용 별도 런타임 — 실제 운영 이력(runtime/)을 건드리지 않는다.
os.environ.setdefault("SDI_MONITOR_RUNTIME", str(ROOT / "runtime_shots"))
shutil.rmtree(os.environ["SDI_MONITOR_RUNTIME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

from sdi_monitor.config import Config  # noqa: E402
from sdi_monitor.server import create_app  # noqa: E402

PORT = 8099
BASE = f"http://127.0.0.1:{PORT}"
OUT = Path(__file__).resolve().parent.parent / "shots"
OUT.mkdir(exist_ok=True)


def main() -> None:
    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    cfg.settings["view"] = "multiview"
    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    time.sleep(8)

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])

        def shot(page, name, wait=2500):
            page.wait_for_timeout(wait)
            page.screenshot(path=str(OUT / name))
            print("·", name)

        # 1) 1440×900 정상
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(BASE, wait_until="load")
        shot(pg, "pc_1440_multiview_normal.png", 4000)

        # 2) CH8 MUX OUT 프리즈 주입 → 4초 뒤 (배너·판정·클립)
        requests.post(f"{BASE}/api/channels/8/fault", json={"kind": "freeze", "on": True}, timeout=5)
        shot(pg, "pc_1440_multiview_fault.png", 5000)

        # 3) 계통도
        pg.click("#view-tabs .tab[data-view=diagram]")
        shot(pg, "pc_1440_diagram_fault.png", 2000)

        # 4) 설정 드로어(텔레그램)
        pg.click("#view-tabs .tab[data-view=multiview]")
        pg.click("#btn-settings")
        shot(pg, "pc_1440_settings.png", 1500)
        pg.click(".dtab[data-panel=input]")
        shot(pg, "pc_1440_input.png", 1200)
        pg.click("#drawer-close")

        # 5) 640×480 컴팩트
        pg2 = browser.new_page(viewport={"width": 640, "height": 480})
        pg2.goto(BASE, wait_until="load")
        shot(pg2, "pc_640x480_multiview.png", 4000)
        pg2.click("#view-tabs .tab[data-view=diagram]")
        shot(pg2, "pc_640x480_diagram.png", 1500)

        # 6) 모바일 390×844 (읽기 전용)
        pg3 = browser.new_page(viewport={"width": 390, "height": 844},
                               device_scale_factor=2, is_mobile=True, has_touch=True)
        pg3.goto(BASE + "/?view=remote", wait_until="load")
        shot(pg3, "mobile_390_multiview.png", 4500)
        pg3.click("#view-tabs .tab[data-view=diagram]")
        pg3.screenshot(path=str(OUT / "mobile_390_diagram.png"), full_page=True)
        print("· mobile_390_diagram.png")

        # 7) 클립 모달 (배너 버튼)
        pg2.click("#view-tabs .tab[data-view=multiview]")
        pg2.wait_for_timeout(800)
        if pg2.locator("#btn-clip").is_visible():
            pg2.click("#btn-clip")
            shot(pg2, "pc_640x480_clip_modal.png", 1200)
        browser.close()

    requests.post(f"{BASE}/api/channels/8/fault", json={"kind": "freeze", "on": False}, timeout=5)
    server.should_exit = True
    time.sleep(1)
    print("done →", OUT)


if __name__ == "__main__":
    main()
