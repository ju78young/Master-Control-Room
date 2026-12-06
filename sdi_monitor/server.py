"""FastAPI 서버 — PC 화면, 사내망 웹(휴대폰·태블릿), 상태 WebSocket, 영상 WebSocket.

영상은 8채널 JPEG를 하나의 WebSocket(/ws/video)으로 다중화해 보낸다. 브라우저가 같은
호스트에 여는 HTTP 연결 수 제한(6개)에 걸리지 않고, 휴대폰에서도 설치 없이 열린다.
개별 채널은 /stream/{ch}.mjpg(MJPEG)로도 볼 수 있어 VLC 등에서 확인할 수 있다.
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import struct
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import (APP_TITLE, CHANNELS, CLIP_DIR, GRAPH_DIR, INPUT_KINDS, RUNTIME_DIR,
                     SAMPLES_DIR, SNAP_DIR, STATIC_DIR, VERSION, Config)
from .engine import MonitorEngine
from .netutil import all_ips, lan_ip, qr_png
from .updater import PAGE_LATEST, UpdateManager

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_local(request: Request | WebSocket) -> bool:
    """조정실 PC에서 연 화면인지. 같은 PC를 LAN 주소로 열어도 로컬로 본다."""
    host = (request.client.host if request.client else "") or ""
    if host in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True
    return host in _OWN_IPS


_OWN_IPS = set(all_ips()) | {lan_ip()}


def _restart_after_update(engine, delay: float = 1.5) -> None:
    """업데이트 스크립트를 띄운 뒤 앱을 끝낸다 — 스크립트가 앱 종료를 기다렸다가 교체한다."""
    time.sleep(delay)
    try:
        engine.stop()
    except Exception:                                        # noqa: BLE001 — 종료는 끝까지
        pass
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:                                        # noqa: BLE001
        pass
    os._exit(0)


def create_app(config: Optional[Config] = None) -> FastAPI:
    config = config or Config()
    engine = MonitorEngine(config)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine.start()
        try:
            yield
        finally:
            engine.stop()

    app = FastAPI(title=APP_TITLE, version=VERSION, lifespan=lifespan,
                  docs_url="/api/docs", redoc_url=None)
    app.state.engine = engine
    app.state.config = config
    updates = UpdateManager(RUNTIME_DIR / "updates")
    app.state.updates = updates

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    # runtime/ 전체를 정적으로 열면 /media/settings.json 으로 봇 토큰이 노출된다.
    # 미디어 하위 폴더만 각각 서빙해 설정·이력·로그 접근을 원천 차단한다.
    for prefix, folder in (("clips", CLIP_DIR), ("snapshots", SNAP_DIR), ("graphs", GRAPH_DIR)):
        folder.mkdir(parents=True, exist_ok=True)
        app.mount(f"/media/{prefix}", StaticFiles(directory=str(folder)),
                  name=f"media-{prefix}")

    def require_control(request: Request) -> None:
        if _is_local(request):
            return
        if config.settings["web"].get("allow_remote_control"):
            return
        raise HTTPException(status_code=403,
                            detail="원격 화면은 읽기 전용입니다. 조정실 PC에서 조작하세요.")

    # ---------- 화면 ----------
    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        p = STATIC_DIR / "index.html"
        if not p.exists():
            return HTMLResponse("<h1>static/index.html 없음</h1>", status_code=500)
        return HTMLResponse(p.read_text(encoding="utf-8"))

    # ---------- 상태 ----------
    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "version": VERSION, "uptime": int(time.time() - engine.started_at)}

    @app.get("/api/state")
    def state() -> dict:
        return engine.snapshot()

    @app.get("/api/channels")
    def channels() -> dict:
        snap = engine.snapshot()
        return {"channels": snap["channels"], "summary": snap["summary"]}

    @app.get("/api/incidents")
    def incidents(limit: int = 100) -> dict:
        return {"incidents": engine.incidents_public(limit)}

    @app.get("/api/report", response_class=HTMLResponse)
    def report(date: str | None = None) -> HTMLResponse:
        if date is not None and not _DATE_RE.match(date):
            raise HTTPException(400, "date는 YYYY-MM-DD 형식이어야 합니다")
        md = engine.report_markdown(date)
        # 마크다운에 섞인 채널 이름·메모 등 사용자 입력을 그대로 HTML로 내보내면 XSS가 된다.
        body = html.escape(md)
        return HTMLResponse(f"<html><head><meta charset='utf-8'><title>일일 리포트</title>"
                            f"<style>body{{background:#0b0e11;color:#dfe7ef;font-family:system-ui;"
                            f"padding:24px;line-height:1.6}}pre{{white-space:pre-wrap;font-size:14px}}"
                            f"</style></head><body><pre>{body}</pre></body></html>")

    @app.get("/api/settings")
    def settings(request: Request) -> dict:
        s = dict(config.settings)
        tg = dict(s["telegram"])
        if not _is_local(request):
            tg["bot_token"] = "***" if tg.get("bot_token") else ""
        s["telegram"] = tg
        return {"settings": s, "samples": sorted(p.name for p in SAMPLES_DIR.glob("*.mp4")),
                "input_kinds": INPUT_KINDS,
                "local": _is_local(request), "version": VERSION, "web_url": engine.web_url()}

    @app.post("/api/settings")
    def save_settings(request: Request, body: dict) -> dict:
        require_control(request)
        tg_patch = body.get("telegram") or {}
        if tg_patch.get("bot_token") == "***":
            tg_patch.pop("bot_token", None)
        if tg_patch:
            config.set_telegram(tg_patch)
            body = {k: v for k, v in body.items() if k != "telegram"}
        if body:
            config.update_settings(body)
        return {"ok": True, "settings": config.settings}

    # ---------- 채널 소스·이름 ----------
    @app.post("/api/channels/{ch}/meta")
    def set_meta(ch: int, request: Request, body: dict) -> dict:
        require_control(request)
        if ch not in range(1, 9):
            raise HTTPException(404, "없는 채널")
        return {"ok": True, "channel": config.set_meta(ch, body)}

    @app.post("/api/channels/{ch}/reset")
    def reset_meta(ch: int, request: Request) -> dict:
        require_control(request)
        if ch not in range(1, 9):
            raise HTTPException(404, "없는 채널")
        return {"ok": True, "channel": config.reset_meta(ch)}

    @app.post("/api/channels/{ch}/source")
    def set_source(ch: int, request: Request, body: dict) -> dict:
        require_control(request)
        if ch not in range(1, 9):
            raise HTTPException(404, "없는 채널")
        raw = str((body or {}).get("path") or (body or {}).get("url") or "").strip()
        if not raw:
            raise HTTPException(400, "경로나 URL이 필요합니다")
        if raw.startswith("decklink"):
            try:
                c = engine.set_input(ch, "decklink", raw.split(":", 1)[-1])
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            return {"ok": True, "ch": ch, "path": c["source"], "channel": engine.input_view(ch),
                    "warnings": config.port_warnings(), "warning_text": config.port_warnings_text()}
        from .sources import resolve as resolve_source
        try:
            resolved, note = resolve_source(raw)
            engine.set_source(ch, resolved, origin=raw if resolved != raw else "")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "ch": ch, "path": resolved, "note": note,
                "channel": engine.input_view(ch)}

    @app.post("/api/channels/sources")
    def set_sources(request: Request, body: dict) -> dict:
        """여러 채널 소스 한번에 — sources[0]이 CH1 … sources[7]이 CH8(빈 칸은 건너뜀)."""
        require_control(request)
        from .sources import resolve as resolve_source
        items = (body or {}).get("sources") or []
        if not isinstance(items, list):
            raise HTTPException(400, "sources는 배열이어야 합니다")
        cache: dict[str, tuple[str, str]] = {}
        applied, errors = [], []
        for idx, raw in enumerate(items[:8], start=1):
            raw = str(raw or "").strip()
            if not raw:
                continue
            try:
                if raw not in cache:
                    cache[raw] = resolve_source(raw)
                resolved, note = cache[raw]
                engine.set_source(idx, resolved, origin=raw if resolved != raw else "")
            except ValueError as exc:
                errors.append(f"CH{idx}: {exc}")
                continue
            applied.append({"ch": idx, "path": resolved, "note": note})
        return {"ok": not errors, "applied": applied, "errors": errors,
                "summary": {"ok": len(applied), "fail": len(errors)},
                "warnings": config.port_warnings(), "warning_text": config.port_warnings_text()}

    @app.post("/api/channels/map")
    def map_folder(request: Request, body: dict) -> dict:
        require_control(request)
        folder = (body or {}).get("folder", "").strip()
        try:
            mapped = config.map_folder(folder)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        for ch, path in mapped.items():
            c = config.channel(ch)
            engine._apply_input(ch, c)
        return {"ok": True, "mapped": {str(k): Path(v).name for k, v in mapped.items()}}

    @app.post("/api/channels/{ch}/fault")
    def set_fault(ch: int, request: Request, body: dict) -> dict:
        require_control(request)
        if ch not in range(1, 9):
            raise HTTPException(404, "없는 채널")
        kind = (body or {}).get("kind", "")
        on = bool((body or {}).get("on", True))
        try:
            return {"ok": True, **engine.set_fault(ch, kind, on)}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/faults/clear")
    def clear_faults(request: Request) -> dict:
        require_control(request)
        engine.clear_faults()
        return {"ok": True}

    # ---------- 입력 (파일 / DeckLink) ----------
    @app.get("/api/decklink/devices")
    def decklink_devices(request: Request) -> dict:
        require_control(request)
        from .decklink import list_devices
        info = list_devices(configured_path=config.settings.get("decklink", {}).get("ffmpeg_path", ""))
        # 보드 포트 1~8 → 장치 이름 (발견 순서). 화면의 포트 선택과 ‘전체 SDI 보드’가 쓴다.
        info["ports"] = [{"port": i + 1, "name": d["name"], "index": d.get("index", i)}
                         for i, d in enumerate(info.get("devices") or [])]
        info["detected"] = bool(info.get("devices"))
        return info

    @app.get("/api/decklink/formats")
    def decklink_formats(request: Request, device: str = "") -> dict:
        require_control(request)
        from .decklink import FORMAT_CHOICES, list_formats
        if not device:
            return {"ok": True, "formats": FORMAT_CHOICES}
        return list_formats(device, config.settings.get("decklink", {}).get("ffmpeg_path", ""))

    @app.post("/api/channels/{ch}/input")
    def set_input(ch: int, request: Request, body: dict) -> dict:
        """입력 종류별 적용 — kind를 주면 새 방식, mode만 주면 v1.0.2 방식."""
        require_control(request)
        if ch not in range(1, 9):
            raise HTTPException(404, "없는 채널")
        body = body or {}
        try:
            if "kind" in body:
                res = engine.apply_input(
                    ch, kind=str(body.get("kind") or ""),
                    path=str(body.get("path") or body.get("url") or ""),
                    device=str(body.get("device") or ""),
                    format_code=str(body.get("format_code") or ""),
                    port_no=body.get("port_no"))
                return {"ok": True, "channel": res["channel"],
                        "input": engine.input_view(ch),
                        "warnings": config.port_warnings(),
                        "warning_text": config.port_warnings_text()}
            c = engine.set_input(ch, str(body.get("mode") or "file"),
                                 str(body.get("device") or ""),
                                 str(body.get("format_code") or ""))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "channel": c, "input": engine.input_view(ch),
                "warnings": config.port_warnings(), "warning_text": config.port_warnings_text()}

    @app.post("/api/input/apply")
    def apply_input(request: Request, body: dict) -> dict:
        """여러 채널 입력 적용 — 성공·실패를 채널별로 집계해 돌려준다."""
        require_control(request)
        specs = (body or {}).get("channels") or []
        if not isinstance(specs, list):
            raise HTTPException(400, "channels는 배열이어야 합니다")
        return engine.apply_inputs(specs)

    @app.post("/api/input/mode")
    def set_input_mode(request: Request, body: dict) -> dict:
        """8채널 일괄 — mode=file이면 모두 테스트 영상, decklink면 devices[0]→CH1 …"""
        require_control(request)
        body = body or {}
        mode = str(body.get("mode") or "file")
        devices = body.get("devices") or []
        if not isinstance(devices, list):
            raise HTTPException(400, "devices는 배열이어야 합니다")
        try:
            res = engine.set_all_inputs(mode, [str(d) for d in devices])
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": res["ok"], "mode": mode, "channels": len(res["applied"]),
                "applied": res["applied"], "errors": res["errors"],
                "summary": res["summary"], "warnings": res["warnings"],
                "warning_text": res.get("warning_text", "")}

    # ---------- 업데이트 ----------
    @app.get("/api/update/check")
    def update_check(timeout: float = 8.0) -> dict:
        """GitHub 최신 릴리즈 조회 — 새 버전·릴리즈 노트·받을 파일."""
        return updates.check(timeout=max(2.0, min(20.0, float(timeout))))

    @app.get("/api/update/status")
    def update_status() -> dict:
        return updates.snapshot()

    @app.get("/api/update/info")
    def update_info() -> dict:
        """화면이 여는 즉시 보여 줄 값 — 현재 버전·설치 형태."""
        snap = updates.snapshot()
        return {"ok": True, "current": VERSION, "page": PAGE_LATEST,
                "context": snap["context"], "state": snap["state"]}

    @app.post("/api/update/download")
    def update_download(request: Request) -> dict:
        require_control(request)
        return updates.start_download()

    @app.post("/api/update/apply")
    def update_apply(request: Request, dry: int = 0) -> dict:
        """내려받은 파일로 설치·재실행 — 조정실 PC(로컬 화면)에서만."""
        require_control(request)
        res = updates.apply(dry_run=bool(dry))
        if res.get("ok") and not dry:
            threading.Thread(target=_restart_after_update, args=(engine,), daemon=True).start()
        return res

    # ---------- 텔레그램 ----------
    @app.get("/api/telegram/updates")
    def telegram_updates(request: Request, token: str = "") -> dict:
        require_control(request)
        return engine.notifier.get_updates(token or None)

    @app.post("/api/telegram/test")
    def telegram_test(request: Request, body: dict | None = None) -> dict:
        require_control(request)
        kind = (body or {}).get("kind", "text")
        return {"ok": True, "result": engine.notifier.test(kind, engine.web_url()),
                "mode": engine.notifier.mode()}

    # ---------- QR ----------
    @app.get("/qr.png")
    def qr() -> FileResponse:
        url = engine.web_url()
        p = qr_png(url)
        if not p or not p.exists():
            raise HTTPException(503, "qrcode 미설치")
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/qr")
    def qr_info() -> dict:
        return {"url": engine.web_url(), "ip": lan_ip(), "png": "/qr.png",
                "port": int(config.settings["web"].get("port", 8080))}

    # ---------- 영상 ----------
    @app.get("/stream/{ch}.mjpg")
    def mjpeg(ch: int) -> StreamingResponse:
        if ch not in range(1, 9):
            raise HTTPException(404, "없는 채널")
        w = engine.workers[ch]

        async def gen():
            while True:
                jpg = w.jpeg
                if jpg:
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                           + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                await asyncio.sleep(0.12)

        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                                 headers={"Cache-Control": "no-store"})

    @app.websocket("/ws/video")
    async def ws_video(ws: WebSocket) -> None:
        await ws.accept()
        engine.clients += 1
        last = {ch: 0.0 for ch in range(1, 9)}
        try:
            while True:
                for ch, w in engine.workers.items():
                    ts, jpg = w.jpeg_snapshot()
                    if jpg and ts > last[ch]:
                        last[ch] = ts
                        await ws.send_bytes(bytes([ch]) + struct.pack(">f", ts) + jpg)
                await asyncio.sleep(0.09)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            engine.clients = max(0, engine.clients - 1)

    @app.websocket("/ws/state")
    async def ws_state(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                await ws.send_json(engine.snapshot())
                await asyncio.sleep(1.0)
        except (WebSocketDisconnect, RuntimeError):
            pass

    return app


app = create_app()
