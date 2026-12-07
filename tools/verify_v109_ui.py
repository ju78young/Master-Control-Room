"""v1.0.9 화면 검증 — 실제 Chromium으로 업데이트 창의 [내려받은 파일]·[폴더 열기]를 눌러 본다.

    LD_LIBRARY_PATH=/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu \
      python3 tools/verify_v109_ui.py

확인 항목
  · 내려받기 완료(`ready`) 상태에서 업데이트 창에 **내려받은 파일 전체 경로**가 보이고
    경로가 모달 밖으로 넘치지 않는지(줄바꿈)
  · **[폴더 열기]** 를 누르면 `POST /api/update/open-folder` 가 불리고, 서버가 실제로
    폴더 열기 함수를 부르는지(시험에서는 실제 탐색기 대신 기록만 한다)
  · 적용이 실패한 상태(`error`)에서도 경로와 [폴더 열기]가 남는지
  · 원격 화면(`?view=remote`)에서는 [폴더 열기]가 숨고, 주소로 직접 보내면 403인지
  · 페이지 오류(자바스크립트 예외) 0건

스크린샷은 /workspace/downloads/v109_*.png 로 남긴다.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/workspace/downloads")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = ROOT / "runtime_uicheck_v109"

os.environ["SDI_MONITOR_RUNTIME"] = str(RUNTIME)
os.environ.setdefault("SDI_MONITOR_HOME", str(ROOT / "runtime_uicheck_v109_home"))
os.environ.setdefault("LD_LIBRARY_PATH", "/workspace/work/_pwlibs/root/usr/lib/x86_64-linux-gnu")
shutil.rmtree(RUNTIME, ignore_errors=True)
shutil.rmtree(os.environ["SDI_MONITOR_HOME"], ignore_errors=True)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sdi_monitor import updater  # noqa: E402
from sdi_monitor.config import Config  # noqa: E402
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

DOWNLOADED = RUNTIME / "updates" / "SDI_Monitor-Setup-v1.0.9.exe"
reveal_calls: list[str] = []


def fake_reveal(path) -> tuple[bool, str]:
    """시험에서는 탐색기를 띄우지 않고 호출만 기록한다."""
    reveal_calls.append(str(path))
    return True, f"파일 위치를 열었습니다: {path}"


def fake_check(current=None, timeout=8.0, system=None, kind=None, opener=None) -> dict:
    """GitHub 조회 대신 v1.0.9 릴리즈가 있는 것처럼 — 화면 흐름만 본다."""
    return {
        "ok": True, "current": current or "1.0.9", "latest": "1.0.9", "has_update": False,
        "tag": "v1.0.9", "name": "SDI Monitor v1.0.9", "notes": "- 윈도우 업데이터 수정",
        "page": "https://github.com/ju78young/Master-Control-Room/releases/tag/v1.0.9",
        "published": "2026-12-07T00:00:00Z", "error": "", "assets": [], "install_kind": "installer",
        "asset": None,
    }


def wait_health(timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                return bool(json.loads(r.read().decode())["ok"])
        except Exception:
            time.sleep(0.3)
    return False


def post(path: str, headers: dict | None = None, base: str | None = None) -> tuple[int, dict]:
    req = urllib.request.Request((base or BASE) + path, method="POST", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:
            body = {}
        return e.code, body


def main() -> int:
    DOWNLOADED.parent.mkdir(parents=True, exist_ok=True)
    DOWNLOADED.write_bytes(b"MZ fake setup")
    updater.reveal_in_folder = fake_reveal
    updater.check = fake_check

    cfg = Config()
    cfg.settings["telegram"]["mock"] = True
    app = create_app(cfg)
    updates = app.state.updates
    updates.state = "ready"
    updates.downloaded = str(DOWNLOADED)
    updates.verified = "SHA-256 확인 (릴리즈 해시)"
    updates.progress = 100.0
    updates.received = updates.total = DOWNLOADED.stat().st_size
    updates.message = "내려받기 완료 — SHA-256 확인 (릴리즈 해시). [적용하고 재시작]을 누르세요."

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    if not wait_health():
        print("서버가 뜨지 않았습니다")
        return 1
    time.sleep(3)

    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE, wait_until="load")
            page.wait_for_selector("#cell-1 canvas", timeout=30000)
            page.wait_for_timeout(2500)

            page.click("#btn-update")
            page.wait_for_selector("#upd:not([hidden])", timeout=10000)
            page.wait_for_selector("#upd-file:not([hidden])", timeout=15000)
            page.wait_for_timeout(600)
            path_text = page.inner_text("#upd-file-path")
            check("내려받은 파일 경로 표시", path_text.strip() == str(DOWNLOADED), path_text[:80])
            check("[폴더 열기] 보임", page.locator("#upd-open").is_visible())
            check("[적용하고 재시작] 보임", page.locator("#upd-apply").is_visible())

            # 경로가 모달 밖으로 넘치지 않는지
            box = page.evaluate("""() => {
                const m = document.querySelector('.upd-box').getBoundingClientRect();
                const f = document.querySelector('#upd-file').getBoundingClientRect();
                const c = document.querySelector('#upd-file-path');
                return {mw: m.width, mx: m.right, fx: f.right, fw: f.width,
                        scroll: c.scrollWidth, client: c.clientWidth};
            }""")
            check("경로 상자가 모달 안", box["fx"] <= box["mx"] + 1, str(box))
            check("경로가 줄바꿈됨(가로 넘침 없음)", box["scroll"] <= box["client"] + 1, str(box))
            page.screenshot(path=str(OUT / "v109_update_ready.png"))

            page.click("#upd-open")
            page.wait_for_timeout(800)
            check("폴더 열기 요청이 서버에 닿음", reveal_calls == [str(DOWNLOADED)], str(reveal_calls))
            page.screenshot(path=str(OUT / "v109_open_folder.png"))

            # 적용 실패 상태에서도 경로가 남는지
            updates.state = "error"
            updates.error = "설치 스크립트를 실행하지 못했습니다: UAC 거부"
            page.evaluate("() => refreshUpdateStatus()")
            page.wait_for_timeout(700)
            check("오류 상태에서도 경로 표시", page.locator("#upd-file").is_visible())
            check("오류 상태에서도 [폴더 열기]", page.locator("#upd-open").is_visible())
            page.screenshot(path=str(OUT / "v109_update_error.png"))

            # 원격 화면 — 버튼은 숨고, 주소로 보내면 403
            page.goto(BASE + "/?view=remote", wait_until="load")
            page.wait_for_timeout(2500)
            page.click("#btn-update")
            page.wait_for_selector("#upd:not([hidden])", timeout=10000)
            page.wait_for_timeout(1200)
            check("원격 화면에서는 경로만", page.locator("#upd-file").is_visible()
                  and not page.locator("#upd-open").is_visible())
            page.screenshot(path=str(OUT / "v109_remote.png"))
            browser.close()
    finally:
        server.should_exit = True
        th.join(10)

    # 원격 흉내 — X-Forwarded-For 가 아니라 실제 클라이언트 주소를 바꿀 수 없으므로
    # 서버 쪽 판정을 잠시 바꿔 확인한다(같은 프로세스).
    import sdi_monitor.server as server_mod
    original = server_mod._is_local
    server_mod._is_local = lambda req: False
    cfg2 = Config()
    cfg2.settings["telegram"]["mock"] = True
    cfg2.settings["web"]["allow_remote_control"] = True
    app2 = create_app(cfg2)
    app2.state.updates.downloaded = str(DOWNLOADED)
    port2 = free_port()
    server2 = uvicorn.Server(uvicorn.Config(app2, host="127.0.0.1", port=port2,
                                            log_level="warning", access_log=False))
    th2 = threading.Thread(target=server2.run, daemon=True)
    th2.start()
    time.sleep(2)
    try:
        status, body = post("/api/update/open-folder", base=f"http://127.0.0.1:{port2}")
        check("원격 요청 403", status == 403, f"{status} {body}")
    finally:
        server_mod._is_local = original
        server2.should_exit = True
        th2.join(10)

    check("자바스크립트 오류 0건", not errors, "; ".join(errors[:3]))
    bad = [c for c in checks if not c[1]]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} 통과")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
