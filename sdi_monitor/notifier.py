"""텔레그램 장애 알림 (계획서 X장 양식).

Bot Token·Chat ID가 없거나 mock 설정이면 실제 발송 대신 runtime/logs/telegram_mock.jsonl
에 기록한다(시연·시험용). api_base를 바꿀 수 있어 시험에서는 가짜 텔레그램 서버로
sendMessage·sendPhoto·sendVideo 요청 형식을 그대로 검증한다.

v1.1.0 — 초보자용 연결:
  · `discover()` : 토큰만 넣으면 getMe로 봇을 확인하고 getUpdates에서 가장 최근 대화의
    chat_id를 찾아 설정에 저장한다(메시지가 아직 없으면 봇 링크와 함께 안내).
  · `history()`  : 앱이 실제로 보낸 알람 기록(성공/실패·시각·종류·내용)을 남긴다 —
    화면의 [텔레그램 창]이 이 기록과 `messages()`의 받은 메시지를 함께 보여 준다.
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

from .config import LOG_DIR, STORAGE


class TelegramNotifier:
    def __init__(self, config) -> None:
        self.config = config
        self.mock_log = LOG_DIR / "telegram_mock.jsonl"

    @staticmethod
    def history_path() -> Path:
        """보낸 알람 기록 파일 — 저장 폴더를 바꾸면 그 폴더를 따른다."""
        return STORAGE.logs / "telegram_sent.jsonl"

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

    def _record_sent(self, method: str, data: dict, files: Optional[dict], result: dict) -> dict:
        """보낸 알람 기록 — 화면 [텔레그램 창]의 ‘보낸 알람’ 목록이 읽는다."""
        text = str(data.get("text") or data.get("caption") or "")
        rec = {
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "method": method,
            "kind": ("사진" if method == "sendPhoto" else
                     "영상" if method == "sendVideo" else "문자"),
            "ok": bool(result.get("ok")),
            "mock": bool(result.get("mock")),
            "status": result.get("status"),
            "description": result.get("description") or result.get("error") or "",
            "skipped": result.get("skipped") or "",
            "chat_id": str(data.get("chat_id") or ""),
            "text": text[:400],
            "file": next(iter(files.values()))[0] if files else "",
        }
        try:
            path = self.history_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:                                    # noqa: BLE001 — 기록 실패가 발송을 막지 않는다
            pass
        return rec

    def _post(self, method: str, data: dict, files: Optional[dict] = None) -> dict:
        s = self.settings
        if not s.get("enabled"):
            res = {"ok": False, "skipped": "disabled", "method": method}
            self._record_sent(method, data, files, res)
            return res
        if s.get("mock") or not self.configured:
            self._record_mock(method, data, files)
            res = {"ok": True, "mock": True, "method": method}
            self._record_sent(method, data, files, res)
            return res
        url = f"{s['api_base'].rstrip('/')}/bot{s['bot_token']}/{method}"
        try:
            r = requests.post(url, data=data, files=files, timeout=25)
            body = {}
            try:
                body = r.json()
            except Exception:
                body = {"raw": r.text[:300]}
            res = {"ok": bool(body.get("ok")), "status": r.status_code, "method": method,
                   "description": body.get("description", "")}
        except Exception as exc:  # 네트워크 오류는 감시 자체를 멈추지 않는다
            res = {"ok": False, "method": method, "error": str(exc)[:200]}
        self._record_sent(method, data, files, res)
        return res

    def send_text(self, text: str) -> dict:
        return self._post("sendMessage", {
            "chat_id": self.settings.get("chat_id", ""),
            "text": text,
            "disable_web_page_preview": "true",
        })

    def send_photo(self, path: Path, caption: str = "") -> dict:
        if not Path(path).exists():
            return {"ok": False, "error": "파일 없음", "method": "sendPhoto"}
        with Path(path).open("rb") as fh:
            return self._post("sendPhoto", {"chat_id": self.settings.get("chat_id", ""),
                                            "caption": caption[:1000]},
                              files={"photo": (Path(path).name, fh, "image/jpeg")})

    def send_video(self, path: Path, caption: str = "") -> dict:
        if not Path(path).exists():
            return {"ok": False, "error": "파일 없음", "method": "sendVideo"}
        with Path(path).open("rb") as fh:
            return self._post("sendVideo", {"chat_id": self.settings.get("chat_id", ""),
                                            "caption": caption[:1000], "supports_streaming": "true"},
                              files={"video": (Path(path).name, fh, "video/mp4")})

    # --- 도우미 ---
    @property
    def bot_username(self) -> str:
        """자동 연결로 확인해 둔 봇 아이디 — 화면의 t.me 링크·안내에 쓴다."""
        return str(self.settings.get("bot_username") or "").strip()

    @property
    def bot_link(self) -> str:
        return f"https://t.me/{self.bot_username}" if self.bot_username else ""

    def _api(self, method: str, token: Optional[str] = None,
             params: Optional[dict] = None, timeout: float = 15.0) -> dict:
        """텔레그램 GET API 호출 — 네트워크·응답 오류를 모두 dict로 돌려준다."""
        token = (token or self.settings.get("bot_token") or "").strip()
        if not token:
            return {"ok": False, "error": "Bot Token을 먼저 입력하세요"}
        base = str(self.settings.get("api_base") or "https://api.telegram.org").rstrip("/")
        try:
            r = requests.get(f"{base}/bot{token}/{method}", params=params or {}, timeout=timeout)
        except Exception as exc:                             # noqa: BLE001 — 화면에 사유만
            return {"ok": False, "error": f"텔레그램에 연결하지 못했습니다: {str(exc)[:160]}"}
        try:
            data = r.json()
        except Exception:                                    # noqa: BLE001
            return {"ok": False, "status": r.status_code,
                    "error": f"응답을 읽지 못했습니다(HTTP {r.status_code})"}
        if not isinstance(data, dict):
            return {"ok": False, "error": "텔레그램 응답 형식이 아닙니다"}
        if not data.get("ok"):
            return {"ok": False, "status": r.status_code,
                    "description": str(data.get("description") or ""),
                    "error": self._describe(data.get("description"))}
        return {"ok": True, "status": r.status_code, "result": data.get("result")}

    @staticmethod
    def _describe(description) -> str:
        """텔레그램 영문 사유 → 화면에 보여 줄 한국어 안내."""
        text = str(description or "")
        low = text.lower()
        if "unauthorized" in low:
            return "토큰이 올바르지 않습니다 — BotFather가 준 토큰을 그대로 붙여넣었는지 확인하세요"
        if "not found" in low:
            return "그런 봇이 없습니다 — 토큰을 다시 확인하세요"
        if "conflict" in low or "webhook" in low:
            return ("다른 곳에서 이 봇의 메시지를 받아 가고 있습니다(웹훅 또는 다른 앱). "
                    "그곳을 끄거나 잠시 뒤 다시 눌러 주세요")
        if "chat not found" in low:
            return "대화방을 찾을 수 없습니다 — 봇에게 /start를 한 번 보낸 뒤 다시 연결하세요"
        if "blocked" in low:
            return "봇이 차단되었습니다 — 텔레그램에서 차단을 풀어 주세요"
        return text or "텔레그램 요청이 실패했습니다"

    def _cached_bot(self) -> dict:
        return {"username": self.bot_username, "link": self.bot_link,
                "name": str(self.settings.get("bot_name") or self.bot_username or "")}

    def get_me(self, token: Optional[str] = None) -> dict:
        """봇 정보 — 토큰이 맞는지, 봇 아이디(username)는 무엇인지."""
        data = self._api("getMe", token)
        if not data.get("ok"):
            return {"ok": False, "error": data.get("error") or "토큰을 확인하지 못했습니다",
                    "status": data.get("status")}
        raw = data.get("result") or {}
        username = str(raw.get("username") or "")
        name = " ".join(x for x in [raw.get("first_name"), raw.get("last_name")] if x) or username
        return {"ok": True, "bot": {"id": raw.get("id"), "username": username, "name": name,
                                      "link": f"https://t.me/{username}" if username else ""}}

    @staticmethod
    def _messages_from(data: dict) -> list[dict]:
        """getUpdates 결과 → 받은 메시지 목록(오래된 것부터)."""
        out: list[dict] = []
        for upd in data.get("result") or []:
            if not isinstance(upd, dict):
                continue
            msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or {}
            chat = msg.get("chat") or {}
            if not chat.get("id"):
                continue
            sender = msg.get("from") or {}
            name = (" ".join(x for x in [sender.get("first_name"), sender.get("last_name")] if x)
                    or chat.get("title") or chat.get("username") or str(chat["id"]))
            text = msg.get("text") or ("[사진]" if msg.get("photo") else
                                       "[파일]" if msg.get("document") else "")
            ts = int(msg.get("date") or 0)
            out.append({
                "chat_id": str(chat["id"]),
                "name": name,
                "username": str(sender.get("username") or ""),
                "type": str(chat.get("type") or ""),
                "text": str(text)[:600],
                "date": ts,
                "at": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "",
                "message_id": msg.get("message_id"),
            })
        out.sort(key=lambda m: (m["date"], m["message_id"] or 0))
        return out

    def get_updates(self, token: Optional[str] = None) -> dict:
        data = self._api("getUpdates", token)
        if not data.get("ok"):
            return {"ok": False, "error": data.get("error") or "최근 메시지를 받지 못했습니다"}
        msgs = self._messages_from(data)
        chats: dict[str, dict] = {}
        for m in msgs:
            chats[m["chat_id"]] = {
                "chat_id": m["chat_id"], "name": m["name"], "username": m["username"],
                "type": m["type"], "last_text": m["text"][:80], "last_date": m["date"],
            }
        return {"ok": True, "chats": sorted(chats.values(), key=lambda c: -c["last_date"]),
                "messages": msgs}

    def messages(self, token: Optional[str] = None, limit: int = 30) -> dict:
        """봇이 받은 최근 메시지 — 내장 텔레그램 창의 대화 목록."""
        if not (token or self.settings.get("bot_token")):
            return {"ok": False, "messages": [], "error": "Bot Token을 먼저 입력하세요"}
        data = self._api("getUpdates", token, timeout=10)
        if not data.get("ok"):
            return {"ok": False, "messages": [], "error": data.get("error") or ""}
        msgs = self._messages_from(data)
        return {"ok": True, "messages": msgs[-max(1, int(limit)):], "error": ""}

    def discover(self, token: Optional[str] = None) -> dict:
        """토큰 하나로 연결 — getMe로 봇을 확인하고 getUpdates에서 chat_id를 찾아 저장한다.

        아직 봇에게 보낸 메시지가 없으면 저장하지 않고, 봇 링크(t.me/…)와 함께
        “한 번 보낸 뒤 다시 눌러 주세요”를 돌려준다.
        """
        token = (token or "").strip()
        if not token:
            return {"ok": False, "need_message": False,
                    "error": "Bot Token을 붙여넣고 다시 눌러 주세요"}
        me = self.get_me(token)
        if not me.get("ok"):
            return {"ok": False, "need_message": False, "error": me.get("error") or ""}
        bot = me["bot"]
        link = bot.get("link") or ""
        upd = self.get_updates(token)
        if not upd.get("ok"):
            return {"ok": False, "need_message": True, "bot": bot, "link": link,
                    "error": upd.get("error") or "봇 대화방을 확인하지 못했습니다"}
        chats = upd.get("chats") or []
        if not chats:
            return {"ok": False, "need_message": True, "bot": bot, "link": link, "chats": [],
                    "message": ("토큰은 확인됐습니다. 이제 봇 대화방에 들어가 /start 나 아무 메시지나 "
                                "한 번 보낸 뒤 [토큰으로 자동 연결]을 다시 눌러 주세요.")}
        # 1:1 대화를 우선하고, 없으면 가장 최근 대화
        chat = next((c for c in chats if c.get("type") == "private"), chats[0])
        self.config.set_telegram({"bot_token": token, "chat_id": chat["chat_id"],
                                  "bot_username": bot.get("username", ""),
                                  "bot_name": bot.get("name", ""),
                                  "enabled": True, "mock": False})
        return {"ok": True, "saved": True, "bot": bot, "link": link, "chat": chat,
                "chats": chats,
                "message": f"{chat['name']} 대화방으로 연결했습니다(chat_id {chat['chat_id']})."
                           " 이제 시험 알림을 한 번 보내 보세요."}

    def history(self, limit: int = 40) -> list[dict]:
        """앱이 보낸 알람 기록 — 최근 것부터."""
        path = self.history_path()
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except Exception:                                    # noqa: BLE001 — 기록이 없으면 빈 목록
            return []
        out: list[dict] = []
        for line in lines[-max(1, int(limit)):]:
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out[::-1]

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
    inc = inc if isinstance(inc, dict) else {}
    try:
        grade = int(inc.get("grade", 1))
    except (TypeError, ValueError):
        grade = 0
    grade_txt = {1: "1등급(즉시)", 2: "2등급", 0: "경고"}.get(grade, "경고")
    verdict = inc.get("verdict") if isinstance(inc.get("verdict"), dict) else {}
    t = inc.get("started_at") if isinstance(inc.get("started_at"), str) else ""
    hm = t[11:19] if len(t) >= 19 else (t or "--:--:--")
    mark = "[시험] " if inc.get("test") else ""
    lines = [
        f"{mark}[SDI 출력 감시] {hm} · {grade_txt}",
        f"지점·증상: {inc.get('badge', '')} {inc.get('title', '')} — {inc.get('test') and '[시험] ' or ''}{inc.get('label', '')} {inc.get('duration_sec', 0)}초",
        f"상·하류: {verdict.get('chain', '')}",
        f"판정: {verdict.get('cause', '판정 정보 없음')} / {verdict.get('note', '')}",
        f"1차 조치: {verdict.get('action', '')}",
        "첨부: 클립 20초(mp4) · 스냅샷 · 라우드니스 그래프",
    ]
    if web_url:
        lines.append(f"원격: {web_url} — 같은 배너·클립 즉시 열람")
    return "\n".join(lines)
