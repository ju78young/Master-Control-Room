"""E2E — 8채널 로딩 → 강제 장애 → 상하류 판정 → 20초 클립 → 텔레그램 API 발송.

실제 텔레그램 대신 로컬 가짜 서버를 띄워 sendMessage / sendVideo 요청 본문까지 확인한다.
(기본 클립 길이 20초를 그대로 쓰므로 30초 안팎 걸린다.)
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import cv2
import numpy as np
import pytest

from sdi_monitor.config import CLIP_DIR, GRAPH_DIR, RUNTIME_DIR, SNAP_DIR, Config
from sdi_monitor.engine import MonitorEngine

pytestmark = pytest.mark.e2e


class FakeTelegram(BaseHTTPRequestHandler):
    received: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        FakeTelegram.received.append({
            "path": self.path,
            "ctype": self.headers.get("Content-Type", ""),
            "body": body[:4000],
            "len": length,
        })
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "result": {"message_id": 1}}).encode())

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "result": []}).encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def fake_tg():
    FakeTelegram.received = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()


def test_full_pipeline(fake_tg):
    cfg = Config()
    cfg.settings["telegram"].update({
        "bot_token": "123:TEST", "chat_id": "777", "enabled": True,
        "mock": False, "api_base": fake_tg, "min_grade": 2,
        "send_photo": True, "send_video": True,
    })
    eng = MonitorEngine(cfg)
    eng.start()
    try:
        time.sleep(6)
        st = eng.snapshot()
        assert len(st["channels"]) == 8
        assert all(c["status"] == "ok" for c in st["channels"]), \
            [(c["badge"], c["issues"]) for c in st["channels"]]

        # CH8 MUX OUT 프리즈 주입 (최종 출력 단독 이상 → 온에어 영향 판정)
        eng.set_fault(8, "freeze", True)
        deadline = time.time() + 12
        inc = None
        while time.time() < deadline:
            inc = eng.snapshot()["latest_incident"]
            if inc:
                break
            time.sleep(0.3)
        assert inc and inc["ch"] == 8 and inc["grade"] == 1
        assert "MUX OUT" in inc["verdict"]["cause"]

        # 20초 클립(전 10초 + 후 10초)과 스냅샷·그래프
        deadline = time.time() + 20
        while time.time() < deadline and not inc.get("clip"):
            time.sleep(0.5)
            inc = eng.snapshot()["latest_incident"]
        assert inc["clip"], "클립이 저장되지 않았습니다"
        clip = RUNTIME_DIR / inc["clip"]
        assert clip.exists() and clip.stat().st_size > 5000
        cap = cv2.VideoCapture(str(clip))
        ok, frame = cap.read()
        assert ok and frame.shape[0] > 100
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 1
        cap.release()
        assert frames > 40 and 18 <= frames / fps <= 22, f"클립 길이 {frames}/{fps}"
        assert (RUNTIME_DIR / inc["snapshot"]).exists()
        deadline = time.time() + 12
        while time.time() < deadline and not inc.get("graph"):
            time.sleep(0.5)
            inc = eng.snapshot()["latest_incident"]
        assert inc.get("graph") and (RUNTIME_DIR / inc["graph"]).exists()

        # 텔레그램: sendMessage + sendPhoto/sendVideo
        # 클립 저장(전 10초+후 10초)이 끝난 뒤 영상 업로드가 이어지므로 여유를 둔다.
        deadline = time.time() + 25
        while time.time() < deadline and not any(
                "/sendVideo" in r["path"] for r in FakeTelegram.received):
            time.sleep(0.5)
        paths = [r["path"] for r in FakeTelegram.received]
        assert any("/sendMessage" in p for p in paths), paths
        assert any("/sendVideo" in p for p in paths), paths
        msg = next(r for r in FakeTelegram.received if "/sendMessage" in r["path"])
        payload = {k: v[0] for k, v in parse_qs(msg["body"].decode()).items()}
        assert payload["chat_id"] == "777"
        assert "1등급" in payload["text"] and "MUX OUT" in payload["text"]
        assert "판정" in payload["text"] and "1차 조치" in payload["text"]
        video = next(r for r in FakeTelegram.received if "/sendVideo" in r["path"])
        assert b'name="video"' in video["body"] and video["len"] > 5000
    finally:
        eng.set_fault(8, "freeze", False)
        eng.stop()
