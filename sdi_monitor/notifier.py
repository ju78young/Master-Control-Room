"""텔레그램 장애 알림 (계획서 X장 양식).

Bot Token·Chat ID가 없거나 mock 설정이면 실제 발송 대신 runtime/logs/telegram_mock.jsonl
에 기록한다(시연·시험용). api_base를 바꿀 수 있어 시험에서는 가짜 텔레그램 서버로
sendMessage·sendPhoto·sendVideo 요청 형식을 그대로 검증한다.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

import requests

from .config import LOG_DIR


class TelegramNotifier:
    def __init__(self, config) -> None:
        self.config = config
        self.mock_log = LOG_DIR / "telegram_mock.jsonl"

    # --- 상태 ---
    @property
    def settings(self) -> dict:
        return self.config.settings["telegram"]

    @property
    def configured(self) -> bool:
        s = self.settings
        return bool(s.get("bot_token") and s.get("chat_id"))

    def mode(self) -> str:
        if not self.settings.get("enabled"):
            return "disabled"
        if self.settings.get("mock") or not self.configured:
            return "mock"
        return "live"

    # --- 발송 ---
    def _record_mock(self, method: str, data: dict, files: Optional[dict]) -> None:
        rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "method": method,
               "data": data, "files": {k: str(getattr(v[1], "name", v[1])) for k, v in (files or {}).items()}}
        self.mock_log.parent.mkdir(parents=True, exist_ok=True)
        with self.mock_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _post(self, method: str, data: dict, files: Optional[dict] = None) -> dict:
        s = self.settings
        if not s.get("enabled"):
            return {"ok": False, "skipped": "disabled", "method": method}
        if s.get("mock") or not self.configured:
            self._record_mock(method, data, files)
            return {"ok": True, "mock": True, "method": method}
        url = f"{s['api_base'].rstrip('/')}/bot{s['bot_token']}/{method}"
        try:
            r = requests.post(url, data=data, files=files, timeout=25)
            body = {}
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text[:300]}
            return {"ok": bool(body.get("ok")), "status": r.status_code, "method": method,
                    "description": body.get("description", "")}
        except Exception as exc:  # 네트워크 오류는 감시 자체를 멈추지 않는다
            return {"ok": False, "method": method, "error": str(exc)[:200]}

    def send_text(self, text: str) -> dict:
        return self._post("sendMessage", {
            "chat_id": self.settings.get("chat_id", ""),
            "text": text,
            "disable_web_page_preview": "true",
        })

    def send_photo(self, path: Path, caption: str = "") -> dict:
        if not Path(path).exists():
            return {"ok": False, "error": "no file"}
        with Path(path).open("rb") as fh:
            return self._post("sendPhoto", {"chat_id": self.settings.get("chat_id", ""),
                                            "caption": caption[:1000]},
                              files={"photo": (Path(path).name, fh, "image/jpeg")})

    def send_video(self, path: Path, caption: str = "") -> dict:
        if not Path(path).exists():
            return {"ok": False, "error": "no file"}
        with Path(path).open("rb") as fh:
            return self._post("sendVideo", {"chat_id": self.settings.get("chat_id", ""),
                                            "caption": caption[:1000], "supports_streaming": "true"},
                              files={"video": (Path(path).name, fh, "video/mp4")})

    # --- 도우미 ---
    def get_updates(self, token: Optional[str] = None) -> dict:
        token = token or self.settings.get("bot_token", "")
        if not token:
            return {"ok": False, "error": "Bot Token을 먼저 입력하세요"}
        base = self.settings.get("api_base", "https://api.telegram.org").rstrip("/")
        try:
            r = requests.get(f"{base}/bot{token}/getUpdates", timeout=15)
            data = r.json()
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}
        chats: dict[str, dict] = {}
        for upd in data.get("result", []):
            msg = upd.get("message") or upd.get("edited_message") or {}
            chat = msg.get("chat") or {}
            if not chat.get("id"):
                continue
            cid = str(chat["id"])
            chats[cid] = {
                "chat_id": cid,
                "name": " ".join(x for x in [chat.get("first_name"), chat.get("last_name")] if x)
                        or chat.get("title") or chat.get("username") or cid,
                "username": chat.get("username", ""),
                "type": chat.get("type", ""),
                "last_text": (msg.get("text") or "")[:80],
                "last_date": msg.get("date", 0),
            }
        return {"ok": bool(data.get("ok")), "chats": sorted(chats.values(),
                                                           key=lambda c: -c["last_date"])}

    def test(self, kind: str = "text", web_url: str = "") -> dict:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        text = f"[SDI 출력 감시] 테스트 발송 · {stamp}\n알림 연동이 정상입니다."
        if kind == "photo":
            from PIL import Image, ImageDraw
            p = LOG_DIR / "telegram_test_photo.jpg"
            img = Image.new("RGB", (960, 540), (11, 14, 17))
            d = ImageDraw.Draw(img)
            d.rectangle([20, 20, 940, 520], outline=(61, 220, 132), width=3)
            d.text((40, 240), "SDI MONITOR TEST FRAME", fill=(230, 245, 255))
            img.save(p, quality=88)
            return self.send_photo(p, text)
        if kind == "video":
            p = LOG_DIR / "telegram_test_clip.mp4"
            try:
                import cv2
                import numpy as np
                w = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*"mp4v"), 7, (320, 180))
                for i in range(14):
                    frame = np.full((180, 320, 3), 18, np.uint8)
                    cv2.putText(frame, "TEST CLIP", (40, 100), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                                (61, 220, 132), 2)
                    w.write(frame)
                w.release()
            except Exception as exc:
                return {"ok": False, "error": f"클립 생성 실패: {exc}"}
            return self.send_video(p, text)
        if web_url:
            text += f"\n원격: {web_url}"
        return self.send_text(text)


def format_incident(inc: dict, web_url: str = "") -> str:
    """계획서 X장 실제 발송 형식."""
    grade = inc.get("grade", 1)
    grade_txt = {1: "1등급(즉시)", 2: "2등급", 0: "경고"}.get(grade, "2등급")
    verdict = inc.get("verdict") or {}
    t = inc.get("started_at", "")
    hm = t[11:19] if len(t) >= 19 else t
    mark = "[시험] " if inc.get("test") else ""
    lines = [
        f"{mark}[SDI 출력 감시] {hm} · {grade_txt}",
        f"지점·증상: {inc.get('badge', '')} {inc.get('title', '')} — {inc.get('test') and '[시험] ' or ''}{inc.get('label', '')} {inc.get('duration_sec', 0)}초",
        f"상·하류: {verdict.get('chain', '')}",
        f"판정: {verdict.get('cause', '')} / {verdict.get('note', '')}",
        f"1차 조치: {verdict.get('action', '')}",
        "첨부: 클립 20초(mp4) · 스냅샷 · 라우드니스 그래프",
    ]
    if web_url:
        lines.append(f"원격: {web_url} — 같은 배너·클립 즉시 열람")
    return "\n".join(lines)
