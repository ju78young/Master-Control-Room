"""FastAPI 서버 — PC 화면, 사내망 웹(휴대폰·태블릿), 상태 WebSocket, 영상 WebSocket.

영상은 8채널 JPEG를 하나의 WebSocket(/ws/video)으로 다중화해 보낸다. 브라우저가 같은
호스트에 여는 HTTP 연결 수 제한(6개)에 걸리지 않고, 휴대폰에서도 설치 없이 열린다.
개별 채널은 /stream/{ch}.mjpg(MJPEG)로도 볼 수 있어 VLC 등에서 확인할 수 있다.
"""
from __future__ import annotations

import asyncio
import html
import os
import queue
import re
import shutil
import struct
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import (APP_TITLE, EXCLUSION_FIELDS, INPUT_KINDS, ISSUE_ORDER, MAX_CHANNELS,
                     SAMPLES_DIR, STATIC_DIR, STORAGE, VERSION, Config, open_folder,
                     pointer_path, set_data_dir)
from . import diagram, filepick
from .engine import MonitorEngine
from .netutil import all_ips, lan_ip, qr_png
from .updater import PAGE_LATEST, UpdateManager

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 업데이트 뒤 브라우저/pywebview가 옛 화면 파일을 재사용하면 새 HTML과 옛 JS가
# 어긋나 메뉴·업데이트 버튼 핸들러가 죽을 수 있다. 화면 파일은 저장하지 않게 하고,
# index가 가리키는 JS/CSS 주소에는 현재 버전을 붙여 버전이 바뀔 때 새로 받게 한다.
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}
_STATIC_ASSET_RE = re.compile(r"(/static/[^\"'\s<>]+\.(?:js|css))(?:\?[^\"'\s<>]*)?")
_VERSION_PILL_RE = re.compile(
    r"(<span class=\"ver-pill\" id=\"app-ver\"[^>]*>)v[^<]+(</span>)"
)


class _NoCacheStaticFiles(StaticFiles):
    """화면 정적 파일을 브라우저 캐시에 남기지 않는다."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(_NO_CACHE_HEADERS)
        return response


def _render_index_html(text: str) -> str:
    """index의 JS/CSS 주소와 버전 표시에 현재 앱 버전을 자동으로 끼워 넣는다."""
    text = _STATIC_ASSET_RE.sub(rf"\1?v={VERSION}", text)
    return _VERSION_PILL_RE.sub(rf"\1v{VERSION}\2", text)


def _is_local(request: Request | WebSocket) -> bool:
    """조정실 PC에서 연 화면인지. 같은 PC를 LAN 주소로 열어도 로컬로 본다."""
    host = (request.client.host if request.client else "") or ""
    if host in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True
    return host in _OWN_IPS


_OWN_IPS = set(all_ips()) | {lan_ip()}


def _restart_after_update(engine, delay: float = 1.5, server=None, shutdown_func=None) -> None:
    """업데이트 스크립트를 띄운 뒤 앱을 끝낸다 — 스크립트가 앱 종료를 기다렸다가 교체한다.

    v1.0.9부터는 `engine.stop()`만 부르고 `os._exit`로 끝내지 않고, 창을 닫을 때와 같은
    `desktop.shutdown`을 부른다 — `instance.json`을 `stopping`으로 바꿨다가 지우고,
    서버 종료 신호를 보내며, 4초 하드 데드라인 워치독을 함께 탄다. 그래야 업데이트로
    앱이 끝난 뒤 두 번째 실행이 죽은 흔적(`instance.json`)을 보고 헤매지 않고, 정리가
    늘어져도 프로세스가 남지 않는다. 시험에서는 shutdown_func를 바꿔 끼운다.
    """
    time.sleep(delay)
    if shutdown_func is None:
        from .desktop import shutdown as shutdown_func
    try:
        shutdown_func(server=server, engine=engine)
    except Exception:                                        # noqa: BLE001 — 종료는 끝까지
        try:
            engine.stop()
        except Exception:                                    # noqa: BLE001
            pass
        try:
            from . import instance

            instance.clear_instance()
        except Exception:                                    # noqa: BLE001
            pass
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:                                    # noqa: BLE001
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
    app.state.server = None          # uvicorn 서버 — __main__이 띄운 뒤 넣어 준다
    app.state.shutdown_hook = None   # [프로그램 종료] 단추가 부를 정리 함수(cmd) — __main__이 넣는다
    updates = UpdateManager(STORAGE.updates)
    app.state.updates = updates

    if STATIC_DIR.exists():
        app.mount("/static", _NoCacheStaticFiles(directory=str(STATIC_DIR)), name="static")

    def ensure_channel(ch: int) -> None:
        if not config.has_channel(ch):
            raise HTTPException(404, "없는 채널")

    def media_base(kind: str) -> Path | None:
        """미디어 종류 → 지금 저장 폴더의 하위 폴더(설정에서 폴더를 바꾸면 즉시 따라간다)."""
        return {"clips": STORAGE.clips, "snapshots": STORAGE.snapshots,
                "graphs": STORAGE.graphs, "logos": STORAGE.logos}.get(kind)

    @app.get("/media/{kind}/{name}")
    def media(kind: str, name: str) -> FileResponse:
        """증거 파일만 서빙 — runtime/ 전체(설정·이력·로그)는 어떤 경로로도 열리지 않는다."""
        base = media_base(kind)
        if base is None or not name or "/" in name or "\\" in name or name in (".", ".."):
            raise HTTPException(404, "없는 파일")
        path = (base / name).resolve()
        try:
            path.relative_to(base.resolve())
        except ValueError:
            raise HTTPException(404, "없는 파일")
        if not path.is_file():
            raise HTTPException(404, "없는 파일")
        return FileResponse(path)

    def require_control(request: Request) -> None:
        if _is_local(request):
            return
        if config.settings["web"].get("allow_remote_control"):
            return
        raise HTTPException(status_code=403,
                            detail="원격 화면은 읽기 전용입니다. 조정실 PC에서 조작하세요.")

    def storage_info() -> dict:
        root = STORAGE.runtime
        info: dict = {"current": str(root), "clips": str(STORAGE.clips),
                      "snapshots": str(STORAGE.snapshots),
                      "pointer": str(pointer_path())}
        try:
            usage = shutil.disk_usage(root)
            info["free_bytes"] = int(usage.free)
            info["free_text"] = f"{usage.free / 1073741824:.1f}GB"
        except OSError:
            info["free_bytes"] = 0
            info["free_text"] = "-"
        try:
            info["clips_count"] = len(list(STORAGE.clips.glob("*.mp4")))
        except OSError:
            info["clips_count"] = 0
        return info

    # ---------- 화면 ----------
    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        p = STATIC_DIR / "index.html"
        if not p.exists():
            return HTMLResponse("<h1>static/index.html 없음</h1>", status_code=500,
                                headers=_NO_CACHE_HEADERS)
        return HTMLResponse(_render_index_html(p.read_text(encoding="utf-8")),
                            headers=_NO_CACHE_HEADERS)

    # ---------- 상태 ----------
    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "version": VERSION, "uptime": int(time.time() - engine.started_at)}

    @app.get("/api/system/ffmpeg")
    def ffmpeg_state() -> dict:
        """지금 쓰는 FFmpeg가 어디서 왔는지(v1.1.1) — 앱 내장·PATH·설정 경로 구분.

        앱에 묶인 FFmpeg(imageio-ffmpeg 정적 빌드)에는 DeckLink 입력이 없으므로,
        SDI 보드를 쓰는 PC에서만 설정에서 DeckLink 지원 FFmpeg 경로를 지정하면 된다.
        """
        from .sysenv import ffmpeg_info

        return ffmpeg_info(config.settings.get("decklink", {}).get("ffmpeg_path", ""))

    @app.post("/api/system/probe-url")
    def probe_url(request: Request, body: dict) -> dict:
        """인터넷 주소가 실제로 재생되는지 짧게 확인한다(v1.1.16).

        소스를 넣은 직후 화면에 "왜 무신호인지"를 바로 보여 주기 위한 점검이다.
        점검이 실패해도 채널 상태는 그대로 두고 결과만 돌려준다.
        """
        require_control(request)
        from .sources import probe_stream, resolve as resolve_source

        raw = str((body or {}).get("url") or (body or {}).get("path") or "").strip()
        if not raw:
            raise HTTPException(400, "확인할 주소가 비었습니다")
        try:
            resolved, note = resolve_source(raw)
        except ValueError as exc:
            return {"ok": False, "url": raw, "detail": str(exc),
                    "hint": str(exc), "resolved": ""}
        out = probe_stream(resolved)
        return {"ok": bool(out.get("ok")), "url": raw, "resolved": resolved,
                "note": note, "detail": out.get("detail", ""),
                "hint": out.get("hint", "")}

    @app.get("/api/state")
    def state() -> dict:
        return engine.snapshot()

    @app.get("/api/channels")
    def channels() -> dict:
        # v1.1.4 — 전체 스냅샷(장애 이력 30건·텔레그램·웹 정보까지)을 만들고
        # 대부분을 버리던 것을, 채널 상태만 만드는 경량 경로로 바꿨다(P5).
        return engine.channels_light()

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
        pick_ok, pick_hint = filepick.available()
        return {"settings": s, "samples": sorted(p.name for p in SAMPLES_DIR.glob("*.mp4")),
                "input_kinds": INPUT_KINDS,
                "issue_items": Config.issue_meta(), "issue_order": ISSUE_ORDER,
                "exclusion_fields": EXCLUSION_FIELDS,
                "preview_profiles": Config.preview_meta(),
                "preview_profile": config.preview_profile(),
                "layout_templates": Config.layout_meta(),
                "display": config.display_settings(),
                # v1.1.6 — 로고 검출: EPG 설정·소스 상태·프로그램 모드
                "epg": config.epg_settings(),
                "epg_status": engine.epg_status(),
                "logo_program_mode": config.program_mode(),
                "local": _is_local(request), "version": VERSION, "web_url": engine.web_url(),
                "storage": storage_info(),
                "pick_file": {"available": bool(pick_ok), "hint": pick_hint},
                "channels": {"base": 8, "extra": len(config.extras), "max": MAX_CHANNELS}}

    @app.post("/api/settings")
    def save_settings(request: Request, body: dict) -> dict:
        require_control(request)
        body = dict(body or {})
        result: dict = {}
        tg_patch = body.get("telegram") or {}
        if tg_patch.get("bot_token") == "***":
            tg_patch.pop("bot_token", None)
        if tg_patch:
            try:
                config.set_telegram(tg_patch)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            body = {k: v for k, v in body.items() if k != "telegram"}
        # 사내 접속 주소(v1.1.6) — 모르는 값이면 400이고 기존 값을 그대로 둔다(원자적).
        if "web" in body:
            web_patch = body.pop("web")
            if not isinstance(web_patch, dict):
                raise HTTPException(400, "web은 {\"internal_url\": ...} 형식입니다")
            try:
                config.set_web_settings(web_patch)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            result["web"] = config.web_settings()
            result["web_url"] = engine.web_url()
        # 장애 기준·제외 규칙 — 검증에 실패하면 기존 값을 그대로 둔다(원자적).
        issue_patch = {k: body.pop(k) for k in ("issues", "exclusions", "channel_rules")
                       if isinstance(body.get(k), dict)}
        # 화질·부하 모드 — 모르는 값이면 400이고 기존 값을 그대로 둔다(원자적).
        preview_key = None
        if "preview" in body:
            prof_patch = body.pop("preview")
            if not isinstance(prof_patch, dict):
                raise HTTPException(400, "preview는 {\"profile\": \"low|medium|high\"} 형식입니다")
            preview_key = prof_patch.get("profile")
        elif "preview_profile" in body:
            preview_key = body.pop("preview_profile")
        if preview_key is not None:
            try:
                config.set_preview_profile(preview_key)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            result["preview"] = engine.apply_preview_profile()
        # 화면 표시 설정(v1.1.5) — 모르는 값이면 400이고 기존 값을 그대로 둔다(원자적).
        if "display" in body:
            disp_patch = body.pop("display")
            if not isinstance(disp_patch, dict):
                raise HTTPException(400, "display는 {\"layout\": ...} 형식입니다")
            try:
                config.set_display_settings(disp_patch)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            result["display"] = config.display_settings()
        # EPG(편성표) 설정(v1.1.6) — 모르는 값이면 400이고 기존 값을 그대로 둔다(원자적).
        if "epg" in body:
            epg_patch = body.pop("epg")
            if not isinstance(epg_patch, dict):
                raise HTTPException(400, "epg는 {\"ubc_url\": ...} 형식입니다")
            try:
                config.set_epg_settings(epg_patch)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            result["epg"] = config.epg_settings()
            result["epg_status"] = engine.epg_status()
        if issue_patch:
            try:
                config.set_issue_settings(issue_patch)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            result["applied"] = engine.apply_issue_settings()
        if body:
            config.update_settings(body)
        return {"ok": True, "settings": config.settings, **result}

    @app.post("/api/settings/issue-defaults")
    def issue_defaults(request: Request) -> dict:
        """기본값 복원 — 항목별 기준·제외 규칙을 배포 기본값으로 되돌리고 바로 반영한다."""
        require_control(request)
        data = config.reset_issue_settings()
        applied = engine.apply_issue_settings()
        return {"ok": True, "applied": applied, **data}

    # ---------- 채널 소스·이름 ----------
    @app.post("/api/channels/{ch}/meta")
    def set_meta(ch: int, request: Request, body: dict) -> dict:
        require_control(request)
        ensure_channel(ch)
        return {"ok": True, "channel": config.set_meta(ch, body)}

    @app.post("/api/channels/{ch}/reset")
    def reset_meta(ch: int, request: Request) -> dict:
        require_control(request)
        ensure_channel(ch)
        return {"ok": True, "channel": config.reset_meta(ch)}

    @app.post("/api/channels/{ch}/source")
    def set_source(ch: int, request: Request, body: dict) -> dict:
        require_control(request)
        ensure_channel(ch)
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

    # ---------- 계통도 배치·화살표 (v1.0.6) ----------
    def _ch_numbers() -> list[int]:
        return [c["ch"] for c in config.channels()]

    @app.get("/api/diagram")
    def diagram_get() -> dict:
        """저장된 계통도 + 기본 배치 — 노드 위치·크기, 화살표(주/예비), 저장 여부."""
        chs = _ch_numbers()
        return {"ok": True, "diagram": diagram.load(chs), "default": diagram.default(chs),
                "templates": diagram.template_meta(),
                "limits": diagram.limits(), "channels": chs, "version": VERSION}

    @app.post("/api/diagram/template")
    def diagram_template(request: Request, body: dict) -> dict:
        """계통도 템플릿 적용(v1.1.5) — 초보자용 배치 3종 중 하나로 통째로 바꾼다."""
        require_control(request)
        chs = _ch_numbers()
        name = str((body or {}).get("name") or "").strip()
        if name not in diagram.DIAGRAM_TEMPLATES:
            raise HTTPException(400, "알 수 없는 계통도 템플릿입니다")
        lay = diagram.template_layout(name, chs)
        return {"ok": True, "diagram": diagram.save(lay["nodes"], lay["edges"], chs)}

    @app.post("/api/diagram/auto-connect")
    def diagram_auto_connect(request: Request) -> dict:
        """화살표 자동 연결(v1.1.5) — 채널 번호 순서대로 주 화살표로 잇는다."""
        require_control(request)
        chs = _ch_numbers()
        cur = diagram.load(chs)
        return {"ok": True, "diagram": diagram.save(cur["nodes"], diagram.auto_edges(chs), chs)}

    @app.put("/api/diagram")
    def diagram_put(request: Request, body: dict) -> dict:
        """화면에서 옮긴 노드 위치·크기와 화살표를 저장한다."""
        require_control(request)
        chs = _ch_numbers()
        body = body or {}
        nodes = body.get("nodes")
        if nodes is not None and not isinstance(nodes, dict):
            raise HTTPException(400, "nodes는 객체여야 합니다")
        edges = body.get("edges")
        if edges is not None and not isinstance(edges, list):
            raise HTTPException(400, "edges는 배열이어야 합니다")
        return {"ok": True, "diagram": diagram.save(nodes, edges, chs)}

    @app.delete("/api/diagram")
    def diagram_reset(request: Request) -> dict:
        """저장된 배치를 지우고 기본 2열 계통도로 되돌린다."""
        require_control(request)
        chs = _ch_numbers()
        diagram.reset()
        return {"ok": True, "diagram": diagram.load(chs), "default": diagram.default(chs),
                "limits": diagram.limits(), "channels": chs}

    # ---------- 보조 소스 (CH9~CH16) ----------
    @app.post("/api/channels/extras")
    def add_extra(request: Request, body: dict) -> dict:
        """SDI 8채널은 그대로 두고 유튜브·RTMP·RTSP·HLS·로컬 파일을 보조 채널로 붙인다."""
        require_control(request)
        body = body or {}
        kind = str(body.get("kind") or "url").strip()
        raw = str(body.get("path") or body.get("url") or body.get("source") or "").strip()
        title = str(body.get("title") or body.get("name") or "").strip()
        if not raw:
            raise HTTPException(400, "주소나 파일 경로가 필요합니다")
        origin = ""
        try:
            if kind == "url":
                from .sources import resolve as resolve_source
                resolved, note = resolve_source(raw)
                origin = raw if resolved != raw else ""
            else:
                resolved, note = raw, ""
            channel = config.add_extra(kind, title, resolved, origin=origin)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        engine.add_channel(channel)
        return {"ok": True, "ch": channel["ch"], "channel": engine.input_view(channel["ch"]),
                "note": note, "channels": len(config.channels())}

    @app.delete("/api/channels/{ch}")
    def remove_extra(ch: int, request: Request) -> dict:
        require_control(request)
        if not config.is_extra(ch):
            raise HTTPException(400, "기본 8채널은 지울 수 없습니다(보조 소스만 삭제)")
        engine.remove_channel(ch)
        config.remove_extra(ch)
        return {"ok": True, "removed": ch, "channels": len(config.channels())}

    # ---------- 로고 검출 (v1.1.6) ----------
    @app.get("/api/channels/{ch}/logo")
    def logo_view(ch: int) -> dict:
        """채널별 로고 상태 — 설정·참조 로고·EPG 판단·지금 측정값."""
        ensure_channel(ch)
        try:
            return {"ok": True, **engine.logo_channel_view(ch)}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/channels/{ch}/logo")
    def logo_save(ch: int, request: Request, body: dict) -> dict:
        """채널별 로고 설정 저장 — 켜기·판정 시간·방식·검사 시간대."""
        require_control(request)
        ensure_channel(ch)
        try:
            cfg = config.set_logo_config(ch, body or {})
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        applied = engine.apply_logo_settings(ch)
        return {"ok": True, "ch": ch, "logo": cfg, **applied}

    @app.post("/api/channels/{ch}/logo/reference")
    async def logo_reference_upload(ch: int, request: Request,
                                    file: UploadFile = File(...)) -> dict:
        """참조 로고 이미지 올리기 — 로고가 또렷한 화면을 잘라 올리면 된다."""
        require_control(request)
        ensure_channel(ch)
        data = await file.read()
        if not data or len(data) > 5 * 1024 * 1024:
            raise HTTPException(400, "로고 이미지 파일이 비었거나 너무 큽니다(5MB 이하)")
        import cv2
        import numpy as np

        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(400, "이미지 파일을 읽지 못했습니다(PNG·JPG)")
        try:
            res = engine.set_logo_reference(ch, img)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, **res,
                "reference_url": f"/media/logos/ch{ch}.png"}

    @app.post("/api/channels/{ch}/logo/reference/capture")
    def logo_reference_capture(ch: int, request: Request, body: dict | None = None) -> dict:
        """지금 화면에서 로고 자리를 잘라 참조 로고로 등록한다.

        body: {"region": [x, y, w, h]} — 0~1 비율. 없으면 화면 전체를 쓴다.
        """
        require_control(request)
        ensure_channel(ch)
        region = (body or {}).get("region")
        try:
            res = engine.capture_logo_reference(ch, region)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, **res,
                "reference_url": f"/media/logos/ch{ch}.png"}

    @app.delete("/api/channels/{ch}/logo/reference")
    def logo_reference_delete(ch: int, request: Request) -> dict:
        require_control(request)
        ensure_channel(ch)
        return {"ok": True, **engine.remove_logo_reference(ch)}

    @app.get("/api/logo/model")
    def logo_model() -> dict:
        """YOLO 로고 모델 상태 — 설치 여부·내려받기 진행."""
        return {"ok": True, **engine.logo_model_status()}

    @app.post("/api/logo/model/download")
    def logo_model_download(request: Request) -> dict:
        """YOLO 로고 모델 내려받기 시작 — 백그라운드에서 받는다."""
        require_control(request)
        return {"ok": True, **engine.download_logo_model()}

    # ---------- 알람 켜기/끄기 (v1.1.14) ----------
    @app.get("/api/alarm")
    def alarm_get() -> dict:
        return {"ok": True, "alarm_on": config.alarm_on()}

    @app.post("/api/alarm")
    def alarm_set(request: Request, body: dict | None = None) -> dict:
        """알람 켜기/끄기 — 끄면 텔레그램·팝업만 멈추고 판정·클립은 계속된다."""
        require_control(request)
        on = bool((body or {}).get("on", True))
        return {"ok": True, **engine.set_alarm_on(on)}

    # ---------- 로고감지 켜기/끄기 (v1.1.6, 옛 이름: 프로그램 모드) ----------
    @app.get("/api/logo/program")
    def program_mode_get() -> dict:
        return {"ok": True, "program_mode": config.program_mode()}

    @app.post("/api/logo/program")
    def program_mode_set(request: Request, body: dict | None = None) -> dict:
        """프로그램 모드 켜기/끄기 — "program" 방식 채널의 로고 검사가 함께 바뀐다."""
        require_control(request)
        on = bool((body or {}).get("on", True))
        return {"ok": True, **engine.set_program_mode(on)}

    # ---------- EPG(편성표) 연동 (v1.1.6) ----------
    @app.get("/api/epg/status")
    def epg_status() -> dict:
        """EPG 소스 상태 — 어떤 소스를 쓰고 있는지, 가져오기 실패가 있는지."""
        return {"ok": True, **engine.epg_status()}

    @app.post("/api/epg/refresh")
    def epg_refresh(request: Request) -> dict:
        """EPG 지금 새로 가져오기 — UBC 홈페이지·XMLTV·플레이아웃을 다시 읽는다."""
        require_control(request)
        return {"ok": True, **engine.refresh_epg()}

    @app.get("/api/epg/program/{ch}")
    def epg_program(ch: int) -> dict:
        """이 채널의 지금 프로그램 — 프로그램 중인지·소스·제목."""
        ensure_channel(ch)
        try:
            now, source, title = config.epg.program_now(ch)
        except Exception as exc:                              # noqa: BLE001 — 상태만
            return {"ok": True, "ch": ch, "program_now": None,
                    "source": "none", "title": "", "error": str(exc)[:200]}
        return {"ok": True, "ch": ch, "program_now": now, "source": source,
                "title": title}

    # ---------- 저장 폴더 ----------
    @app.get("/api/storage")
    def storage_get(request: Request) -> dict:
        require_control(request)
        return {"ok": True, **storage_info()}

    # ---------- 프로그램 종료·창 앞으로 (v1.0.8) ----------
    @app.post("/api/shutdown")
    def shutdown(request: Request) -> dict:
        """화면 위 [프로그램 종료] — 로컬(조정실 PC) 요청만 받는다.

        서버를 끝내는 일은 화면이 사내망에 열려 있으면 누구나 누를 수 있으므로
        `_is_local`로 막는다. 응답이 먼저 나가도록 종료는 조금 뒤에 시작한다.
        """
        if not _is_local(request):
            raise HTTPException(403, "조정실 PC 화면에서만 종료할 수 있습니다")
        hook = getattr(app.state, "shutdown_hook", None)

        def _run() -> None:
            time.sleep(0.25)                     # 응답이 클라이언트에 도착할 시간
            if hook is not None:
                try:
                    hook()
                    return
                except Exception:                        # noqa: BLE001 — 아래 대체 경로로
                    pass
            try:
                engine.stop()
            except Exception:                            # noqa: BLE001
                pass
            srv = getattr(app.state, "server", None)
            if srv is not None:
                try:
                    srv.should_exit = True
                except Exception:                        # noqa: BLE001
                    pass

        threading.Thread(target=_run, name="shutdown-request", daemon=True).start()
        return {"ok": True, "shutting_down": True}

    @app.post("/api/instance/raise")
    def raise_instance(request: Request) -> dict:
        """두 번째 실행이 보내는 ‘창을 앞으로’ 요청 — 로컬 요청만."""
        if not _is_local(request):
            raise HTTPException(403, "로컬 요청만 받습니다")
        from . import desktop

        raised = False
        try:
            raised = bool(desktop.raise_window())
        except Exception:                                    # noqa: BLE001
            raised = False
        port = int(config.settings["web"].get("port", 8080))
        url = f"http://127.0.0.1:{port}"
        if not raised:
            from .sysenv import open_in_browser

            open_in_browser(url)
        return {"ok": True, "raised": raised, "url": url}

    @app.post("/api/storage")
    def storage_set(request: Request, body: dict) -> dict:
        """클립·스냅샷·이력 저장 폴더 변경 — 쓰기 검증 후 즉시 적용하고 위치를 기억한다."""
        require_control(request)
        path = str((body or {}).get("path") or "").strip()
        try:
            res = set_data_dir(path)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        config.on_storage_changed()
        engine._event_log = STORAGE.logs / "events.jsonl"
        updates.dir = STORAGE.updates
        return {"ok": True, **res, "storage": storage_info()}

    @app.post("/api/storage/open")
    def storage_open(request: Request, body: dict | None = None) -> dict:
        require_control(request)
        target = str((body or {}).get("path") or "").strip() or str(STORAGE.runtime)
        ok, detail = open_folder(target)
        return {"ok": ok, "path": detail, "message": "" if ok else detail}

    @app.post("/api/channels/{ch}/fault")
    def set_fault(ch: int, request: Request, body: dict) -> dict:
        require_control(request)
        ensure_channel(ch)
        kind = (body or {}).get("kind", "")
        on = bool((body or {}).get("on", True))
        try:
            return {"ok": True, **engine.set_fault(ch, kind, on)}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    # ---------- 데모: 신호 강제 끊김 (v1.1.0) ----------
    @app.post("/api/channels/{ch}/demo-cut")
    def demo_cut(ch: int, request: Request, body: dict | None = None) -> dict:
        """한 채널의 신호를 실제로 끊긴 것처럼 만든다 — 계통도·알람 시험용."""
        require_control(request)
        ensure_channel(ch)
        on = bool((body or {}).get("on", True))
        try:
            res = engine.set_demo_cut(ch, on)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, **res, "demo_cuts": engine.demo_cuts()}

    @app.post("/api/demo-cut")
    def demo_cut_many(request: Request, body: dict | None = None) -> dict:
        """여러 채널(또는 전체)의 데모 끊김을 한 번에 켜고 끈다."""
        require_control(request)
        body = body or {}
        on = bool(body.get("on", True))
        raw = body.get("channels")
        if raw in (None, "", "all", "*"):
            targets = config.all_channel_nos()
        elif isinstance(raw, list):
            targets = []
            for item in raw:
                try:
                    targets.append(int(item))
                except (TypeError, ValueError):
                    pass
        else:
            raise HTTPException(400, "channels는 배열 또는 all이어야 합니다")
        applied, errors = [], []
        for ch in dict.fromkeys(targets):
            if not config.has_channel(ch):
                errors.append({"ch": ch, "error": "없는 채널"})
                continue
            try:
                engine.set_demo_cut(ch, on)
                applied.append(ch)
            except ValueError as exc:
                errors.append({"ch": ch, "error": str(exc)})
        return {"ok": not errors, "on": on, "applied": applied, "errors": errors,
                "demo_cuts": engine.demo_cuts(),
                "summary": {"ok": len(applied), "fail": len(errors)}}

    # ---------- 파일 선택 창 (v1.1.0) ----------
    @app.post("/api/system/pick-file")
    def pick_file(request: Request, body: dict | None = None) -> dict:
        """조정실 PC의 OS 파일 선택 창을 띄운다 — 고른 경로만 돌려준다.

        대화상자는 **그 PC 화면 앞에** 뜨는 창이므로 로컬(조정실 PC) 요청만 받는다.
        띄울 수 없는 환경(헤드리스·원격 서버)에서는 200과 함께 ok=False·사유를 준다.
        """
        if not _is_local(request):
            raise HTTPException(403, "파일 선택 창은 조정실 PC 화면에서만 열 수 있습니다")
        body = body or {}
        multiple = bool(body.get("multiple", True))
        title = str(body.get("title") or "감시할 영상 파일 선택")[:80]
        directory = str(body.get("directory") or "")
        kinds = body.get("kinds") if isinstance(body.get("kinds"), list) else None
        fn = getattr(app.state, "pick_files", None) or filepick.pick_files
        try:
            res = fn(multiple=multiple, title=title, directory=directory, kinds=kinds)
        except TypeError:
            # 시험·확장에서 인자를 덜 받는 함수를 끼웠을 때
            res = fn(multiple=multiple, title=title, directory=directory)
        except Exception as exc:                             # noqa: BLE001 — 화면에 사유만
            raise HTTPException(500, f"파일 선택 창을 열지 못했습니다: {str(exc)[:200]}")
        if not isinstance(res, dict):
            raise HTTPException(500, "파일 선택기 응답 형식이 잘못되었습니다")
        return {"ok": bool(res.get("ok")), **res}

    @app.post("/api/input/bulk-file")
    def bulk_file(request: Request, body: dict) -> dict:
        """고른 로컬 파일을 여러 채널에 한 번에 — 같은 파일(동일 소스) 또는 순서대로 매핑."""
        require_control(request)
        body = body or {}
        raw_ch = body.get("channels")
        if not isinstance(raw_ch, list) or not raw_ch:
            raise HTTPException(400, "파일을 넣을 채널을 하나 이상 고르세요")
        paths = body.get("paths")
        if paths is None:
            paths = [body.get("path")]
        if not isinstance(paths, list):
            raise HTTPException(400, "paths는 배열이어야 합니다")
        paths = [str(p).strip() for p in paths if str(p or "").strip()]
        if not paths:
            raise HTTPException(400, "넣을 파일을 고르세요")
        mode = str(body.get("mode") or "same")
        if mode not in ("same", "map"):
            mode = "same"
        channels: list[int] = []
        bad: list[dict] = []
        for item in raw_ch:
            try:
                ch = int(item)
            except (TypeError, ValueError):
                bad.append({"ch": 0, "error": "채널 번호가 잘못되었습니다"})
                continue
            if not config.has_channel(ch):
                bad.append({"ch": ch, "error": "없는 채널입니다"})
                continue
            if ch not in channels:
                channels.append(ch)
        if not channels:
            raise HTTPException(400, "채널을 하나 이상 고르세요")
        specs: list[dict] = []
        mapping: list[dict] = []
        if mode == "same":
            for ch in channels:
                specs.append({"ch": ch, "kind": "file", "path": paths[0]})
                mapping.append({"ch": ch, "path": paths[0]})
        else:
            for idx, ch in enumerate(channels):
                if idx >= len(paths):
                    bad.append({"ch": ch, "error": f"파일이 모자랍니다(고른 파일 {len(paths)}개)"})
                    continue
                specs.append({"ch": ch, "kind": "file", "path": paths[idx]})
                mapping.append({"ch": ch, "path": paths[idx]})
        res = engine.apply_inputs(specs)
        errors = list(res.get("errors") or []) + bad
        applied = list(res.get("applied") or [])
        return {**res, "mode": mode, "mapping": mapping, "errors": errors,
                "summary": {"ok": len(applied), "fail": len(errors)},
                "ok": not errors}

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
        ensure_channel(ch)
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
            threading.Thread(target=_restart_after_update, args=(engine,),
                             kwargs={"server": app.state.server}, daemon=True).start()
        return res

    @app.post("/api/update/open-folder")
    def update_open_folder(request: Request) -> dict:
        """내려받은 업데이트 파일 위치 열기 — 조정실 PC(로컬)에서만.

        자동 적용이 실패해도(권한·파일 잠금·UAC 거부) 다시 내려받지 않고 받아 둔 파일을
        탐색기·Finder에서 찾아갈 수 있게 한다. `allow_remote_control` 설정과 무관하게
        원격 화면에는 열어 주지 않는다 — 남의 PC 화면에 창을 띄우는 요청이기 때문이다.
        """
        if not _is_local(request):
            raise HTTPException(status_code=403,
                                detail="폴더 열기는 조정실 PC에서만 할 수 있습니다.")
        return updates.reveal_downloaded()

    # ---------- 텔레그램 ----------
    @app.get("/api/telegram/updates")
    def telegram_updates(request: Request, token: str = "") -> dict:
        require_control(request)
        return engine.notifier.get_updates(token or None)

    @app.post("/api/telegram/discover")
    def telegram_discover(request: Request, body: dict | None = None) -> dict:
        """토큰만으로 연결 — getMe로 봇 확인 → getUpdates에서 chat_id를 찾아 저장."""
        require_control(request)
        token = str((body or {}).get("token") or "").strip()
        res = engine.notifier.discover(token or None)
        return {"ok": bool(res.get("ok")), "mode": engine.notifier.mode(),
                "bot_username": engine.notifier.bot_username,
                "bot_link": engine.notifier.bot_link, **res}

    @app.get("/api/telegram/history")
    def telegram_history(request: Request, limit: int = 40) -> dict:
        """내장 텔레그램 창 — 앱이 보낸 알람 기록 + 봇이 받은 최근 메시지."""
        require_control(request)
        n = max(1, min(200, int(limit)))
        msgs = engine.notifier.messages(limit=min(n, 50))
        return {"ok": True, "mode": engine.notifier.mode(),
                "configured": engine.notifier.configured,
                "has_token": bool(str(config.settings["telegram"].get("bot_token") or "").strip()),
                "bot": engine.notifier._cached_bot(),
                "sent": engine.notifier.history(n),
                "messages": msgs.get("messages") or [],
                "messages_error": msgs.get("error") or "",
                "settings": {"min_grade": config.settings["telegram"].get("min_grade", 2),
                             "chat_id": config.settings["telegram"].get("chat_id", "")}}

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
                "port": int(config.settings["web"].get("port", 8080)),
                "auto": engine.web_url_auto()}

    # ---------- 텔레그램 봇 QR (v1.1.6) ----------
    @app.get("/api/telegram/qr")
    def telegram_qr() -> FileResponse:
        """알림 봇 QR — 봇 초대 링크(t.me/...) QR. 로그인용 QR이 아니다."""
        url = config.telegram_bot_url()
        p = qr_png(url, STORAGE.runtime / "bot-qr.png")
        if not p or not p.exists():
            raise HTTPException(503, "qrcode 미설치")
        return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/telegram/bot")
    def telegram_bot() -> dict:
        """지금 알림 봇 주소 — QR 코드가 가리키는 주소와 같다."""
        return {"ok": True, "bot_url": config.telegram_bot_url(),
                "bot_username": str(config.settings["telegram"].get("bot_username") or ""),
                "bot_name": str(config.settings["telegram"].get("bot_name") or ""),
                "qr_png": "/api/telegram/qr"}

    # ---------- 영상 ----------
    @app.get("/stream/{ch}.mjpg")
    def mjpeg(ch: int) -> StreamingResponse:
        ensure_channel(ch)
        w = engine.workers.get(ch)
        if w is None:
            raise HTTPException(404, "없는 채널")

        async def gen():
            # v1.1.4 — 바뀐 JPEG만 보낸다(P4). 정지 화면이어도 0.12초마다 같은
            # 바이트를 반복 전송하던 것을 없애고, 안 바뀌면 0.5초 간격으로만 확인한다.
            last_sent = -1.0
            while True:
                ts, jpg = w.jpeg_snapshot()
                if jpg and ts != last_sent:
                    last_sent = ts
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                           + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                    await asyncio.sleep(0.12)
                else:
                    await asyncio.sleep(0.5)

        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                                 headers={"Cache-Control": "no-store"})

    # ---------- 실시간 오디오 (확대 화면) ----------
    @app.get("/api/audio/{ch}")
    def audio_info(ch: int) -> dict:
        ensure_channel(ch)
        w = engine.workers.get(ch)
        info = w.audio_status() if w else {"available": False, "sample_rate": 48000,
                                          "channels": 2, "subscribers": 0, "blocks": 0}
        return {"ok": True, "ch": ch, "ws": f"/ws/audio/{ch}", **info}

    @app.websocket("/ws/audio/{ch}")
    async def ws_audio(ws: WebSocket, ch: int) -> None:
        """한 채널의 실시간 PCM(48kHz·16bit·스테레오) — 화면이 붙은 동안만 흘린다."""
        await ws.accept()
        w = engine.workers.get(ch)
        if w is None:
            await ws.send_json({"type": "error", "message": "없는 채널입니다"})
            await ws.close()
            return
        q = w.audio_hub.subscribe()
        try:
            await ws.send_json({"type": "info", "ch": ch,
                                "available": bool(getattr(w, "audio_available", False)),
                                "sample_rate": w.audio_hub.sample_rate,
                                "channels": w.audio_hub.channels, "format": "s16le"})
            while True:
                try:
                    block = q.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.01)
                    continue
                await ws.send_bytes(block)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            w.audio_hub.unsubscribe(q)

    @app.websocket("/ws/video")
    async def ws_video(ws: WebSocket) -> None:
        await ws.accept()
        engine.client_connected()
        last = {ch: 0.0 for ch in list(engine.workers)}
        start = 0      # 이번 틱에 먼저 보낼 채널 — 밀려도 뒤 채널이 굶지 않게 돌린다
        try:
            while True:
                # v1.1.4 — 한 틱의 전송 예산은 50ms(P4). 느린 클라이언트에 오래된
                # 프레임을 무한정 쌓지 않고, 이번 틱에 못 보낸 채널은 다음 틱에
                # 최신 프레임만 보낸다(오래된 건 버린다).
                tick_start = time.monotonic()
                workers = list(engine.workers.items())
                n = len(workers)
                for k in range(n):
                    i = (start + k) % n
                    ch, w = workers[i]
                    ts, jpg = w.jpeg_snapshot()
                    # 화면이 붙은 뒤 추가한 채널은 last에 없다 — get으로 읽는다.
                    if jpg and ts > last.get(ch, 0.0):
                        last[ch] = ts
                        await ws.send_bytes(bytes([ch]) + struct.pack(">f", ts) + jpg)
                        if time.monotonic() - tick_start > 0.05:
                            start = (i + 1) % n   # 못 보낸 다음 채널부터 이어서
                            break
                # 0.09초 대기는 화면을 11fps 아래로 묶었다(목표 15~30fps).
                await asyncio.sleep(0.03)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            engine.client_disconnected()

    @app.websocket("/ws/state")
    async def ws_state(ws: WebSocket) -> None:
        await ws.accept()
        engine.client_connected()
        try:
            while True:
                await ws.send_json(engine.snapshot())
                await asyncio.sleep(1.0)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            engine.client_disconnected()

    return app


app = create_app()
