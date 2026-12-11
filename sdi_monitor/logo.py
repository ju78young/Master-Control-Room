"""로고 검출 (v1.1.6) — 화면에 방송 로고가 있는지 확인한다.

로고는 프로그램이 나갈 때만 화면에 나오고, 광고 시간에는 안 나올 수 있다.
그래서 '로고 없음'을 무조건 장애로 보지 않는다 — 채널별 검사 시간대(편성표 기준
시간대)나 프로그램 모드(운영자가 지금 프로그램 중이라고 표시) 안에서만 검사하고,
시간대 밖에는 검사를 끄거나 경고만 띄운다. 광고 시간 오알람 방지.

검출 방식은 두 가지다.

1. 템플릿 매칭(기본·항상 가능): 운영자가 등록한 참조 로고 이미지와 화면을
   비교한다. 모델 다운로드가 필요 없고 CPU에서 1초에 한 번만 검사하므로 가볍다.
   참조 로고는 [현재 화면 캡처]로 등록하거나 이미지 파일을 올린다.
2. YOLO(선택): 로고·자막·워터마크를 찾도록 튜닝된 YOLO 모델로 화면 어디에든
   있는 로고를 찾는다. `ultralytics`가 설치돼 있고 모델 파일을 처음 실행 때
   내려받아야 쓸 수 있다. 모델이 없으면 템플릿 방식으로 물러나고, 참조 로고도
   없으면 로고 검사는 조용히 꺼진다 — 기존 판정은 그대로 동작한다.
"""
from __future__ import annotations

import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

# 로고·자막·워터마크 검출용으로 튜닝된 YOLO 모델(Hugging Face).
# 클래스: 0 자막(subtitle) · 1 워터마크(watermark) · 2 로고(logo) · 3 기타 화면 글자.
LOGO_MODEL_NAME = "yolo26n-video-detecter"
LOGO_MODEL_URL = ("https://huggingface.co/BnhHo/yolo26n-video-detecter"
                  "/resolve/main/weights/best.pt")
LOGO_MODEL_FILE = "yolo26n-logo.pt"
LOGO_MODEL_SIZE_MB = 5.0      # nano 계열 — 내려받기·실행 모두 가볍다

LOGO_BACKENDS = ("auto", "template", "yolo")
LOGO_SCHEDULE_MODES = ("always", "windows", "program", "epg")
LOGO_OUTSIDE = ("off", "warn")

# YOLO 모델 내려받기 상태 — 채널과 무관하게 하나만 유지한다(어느 채널에서
# 시작해도 같은 내려받기를 보고, 두 번 받지 않는다).
_MODEL_DL_LOCK = threading.Lock()
_MODEL_DL = {"downloading": False, "error": ""}


def logo_model_status(models_dir: Path) -> dict:
    """YOLO 로고 모델 상태 — 설치 여부·파일·내려받기 진행."""
    installed = False
    try:
        import ultralytics  # noqa: F401
        installed = True
    except Exception:
        installed = False
    path = Path(models_dir) / LOGO_MODEL_FILE
    with _MODEL_DL_LOCK:
        downloading = _MODEL_DL["downloading"]
        error = _MODEL_DL["error"]
    return {
        "yolo_installed": installed,
        "model_downloaded": path.is_file(),
        "model_downloading": downloading,
        "model_error": error,
        "model_url": LOGO_MODEL_URL,
        "model_file": LOGO_MODEL_FILE,
        "model_size_mb": LOGO_MODEL_SIZE_MB,
    }


def ensure_logo_model_async(models_dir: Path) -> bool:
    """YOLO 모델 내려받기를 백그라운드에서 시작한다 — 이미 있으면 False."""
    path = Path(models_dir) / LOGO_MODEL_FILE
    if path.is_file():
        return False
    with _MODEL_DL_LOCK:
        if _MODEL_DL["downloading"]:
            return False
        _MODEL_DL["downloading"] = True
        _MODEL_DL["error"] = ""

    def _run() -> None:
        tmp = path.with_suffix(".tmp")
        try:
            Path(models_dir).mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(LOGO_MODEL_URL, tmp)
            tmp.replace(path)
            with _MODEL_DL_LOCK:
                _MODEL_DL["error"] = ""
        except Exception as exc:                           # noqa: BLE001 — 상태만 남긴다
            with _MODEL_DL_LOCK:
                _MODEL_DL["error"] = str(exc)[:200]
            try:
                tmp.unlink()
            except OSError:
                pass
        finally:
            with _MODEL_DL_LOCK:
                _MODEL_DL["downloading"] = False

    threading.Thread(target=_run, name="logo-model-dl", daemon=True).start()
    return True

LOGO_DEFAULT = {
    "enabled": False,          # 채널별 로고 검출 켜기 — 기본은 꺼짐(광고 시간 오알람 방지)
    "sec": 10.0,               # 로고가 안 보이면 장애로 판정하는 시간(초)
    "backend": "auto",         # auto: YOLO 있으면 YOLO, 없으면 템플릿
    "threshold": 0.7,          # 템플릿 매칭 일치도(0~1) — 낮추면 잘 잡히지만 오탐 가능
    "reference": "",           # 참조 로고 파일명(runtime/logos/chN.png) — 없으면 템플릿 불가
    "region": None,            # 로고가 있을 자리 [x, y, w, h] (0~1) — 없으면 화면 전체에서 찾음
    # 검사 시간대 — 기본은 EPG(편성표) 기준이다. EPG에 이 채널·시각 편성표가
    # 없으면 아래 시간대(windows)로 폴백하고, 그것도 없으면 검사를 쉰다.
    #   always: 항상 검사 · windows: 아래 시간대에만 검사
    #   program: 프로그램 모드일 때만 검사 · epg: 편성표상 프로그램 중일 때만 검사
    #   outside: 시간대 밖 동작 — off(검사 끔) · warn(경고만 띄움, 1·2등급 장애 아님)
    "schedule": {"mode": "epg", "windows": [], "outside": "off"},
}

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_hhmm(value) -> Optional[int]:
    """'HH:MM' → 자정부터의 분. 잘못된 값은 None."""
    m = _HHMM.match(str(value or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _clean_window(raw) -> Optional[dict]:
    """시간대 한 개 검증 — {"start": "HH:MM", "end": "HH:MM", "days": [0..6]}.

    end가 start보다 이르면 자정을 넘는 시간대(예: 22:00~02:00)로 본다.
    end "24:00"은 그날 끝(자정)으로 본다. days가 없으면 매일(월~일)이다.
    0=월요일 … 6=일요일.
    """
    if not isinstance(raw, dict):
        return None
    start = parse_hhmm(raw.get("start"))
    end_raw = str(raw.get("end") or "").strip()
    end = 1440 if end_raw == "24:00" else parse_hhmm(end_raw)
    if start is None or end is None or start == end:
        return None
    days = raw.get("days")
    if days is None:
        days = [0, 1, 2, 3, 4, 5, 6]
    elif isinstance(days, list):
        try:
            days = sorted({int(d) for d in days if 0 <= int(d) <= 6})
        except (TypeError, ValueError):
            return None
        if not days:
            return None
    else:
        return None
    return {"start": raw["start"], "end": raw["end"], "days": days}


def in_windows(windows, dt: Optional[datetime] = None) -> bool:
    """지금(dt)이 검사 시간대 안에 있는지 — 요일·자정 넘김까지 본다."""
    dt = dt or datetime.now()
    minute = dt.hour * 60 + dt.minute
    weekday = dt.weekday()
    for raw in windows or []:
        w = _clean_window(raw)
        if w is None or weekday not in w["days"]:
            continue
        s = parse_hhmm(w["start"])
        e = 1440 if w["end"] == "24:00" else parse_hhmm(w["end"])
        if s is None or e is None:
            continue
        if s < e:
            if s <= minute < e:
                return True
        elif minute >= s or minute < e:      # 자정을 넘는 시간대
            return True
    return False


def logo_mode_for(logo_cfg: Optional[dict], program_mode: bool = False,
                  dt: Optional[datetime] = None,
                  epg_now: Optional[bool] = None) -> str:
    """이 채널의 지금 로고 검사 방식 — "off" | "check" | "warn".

    - 검출이 꺼져 있으면 off.
    - always: 항상 check. windows: 시간대 안이면 check, 밖이면 outside 설정.
    - program: 프로그램 모드면 check, 아니면 outside 설정.
    - epg: 편성표상 프로그램 중이면 check, 아니면 outside 설정.
      EPG에 편성표가 없으면(epg_now=None) 시간대(windows)로 폴백한다.
    - outside "off"면 시간대 밖에는 검사를 끄고, "warn"이면 경고(0등급)만 띄운다.
    """
    cfg = normalize_logo_config(logo_cfg)
    if not cfg["enabled"]:
        return "off"
    sched = cfg["schedule"]
    mode = sched["mode"]
    if mode == "always":
        return "check"
    inside: Optional[bool] = None
    if mode == "program":
        inside = bool(program_mode)
    elif mode == "epg":
        if epg_now is not None:
            inside = bool(epg_now)
        else:
            # EPG에 편성표가 없으면 시간대 설정으로 폴백한다.
            inside = in_windows(sched["windows"], dt)
    else:                                    # windows
        inside = in_windows(sched["windows"], dt)
    if inside:
        return "check"
    return "warn" if sched["outside"] == "warn" else "off"


def normalize_logo_config(raw: Optional[dict]) -> dict:
    """채널별 로고 설정 검증·기본값 채우기 — 잘못된 값은 ValueError."""
    import copy

    cfg = copy.deepcopy(LOGO_DEFAULT)
    if not raw:
        return cfg
    if not isinstance(raw, dict):
        raise ValueError("로고 설정은 객체 형식입니다")
    if "enabled" in raw:
        cfg["enabled"] = bool(raw["enabled"])
    if "sec" in raw:
        try:
            sec = float(raw["sec"])
        except (TypeError, ValueError):
            raise ValueError("로고 판정 시간은 숫자(초)여야 합니다")
        if not 1.0 <= sec <= 300.0:
            raise ValueError("로고 판정 시간은 1~300초 사이여야 합니다")
        cfg["sec"] = round(sec, 1)
    if "backend" in raw:
        b = str(raw["backend"] or "").strip()
        if b not in LOGO_BACKENDS:
            raise ValueError(f"알 수 없는 로고 검출 방식: {raw['backend']!r} (auto·template·yolo)")
        cfg["backend"] = b
    if "threshold" in raw:
        try:
            th = float(raw["threshold"])
        except (TypeError, ValueError):
            raise ValueError("로고 일치도는 숫자여야 합니다")
        if not 0.3 <= th <= 0.95:
            raise ValueError("로고 일치도는 0.3~0.95 사이여야 합니다")
        cfg["threshold"] = round(th, 2)
    if "reference" in raw:
        ref = str(raw["reference"] or "").strip()
        if ref and ("/" in ref or "\\" in ref or ref in (".", "..")):
            raise ValueError("참조 로고 파일명이 잘못되었습니다")
        cfg["reference"] = ref
    if "region" in raw:
        region = raw["region"]
        if region is not None:
            try:
                x, y, w, h = (float(v) for v in region)
            except (TypeError, ValueError):
                raise ValueError("로고 자리(region)는 [x, y, w, h] 숫자 4개입니다")
            if not (0.0 <= x < 1.0 and 0.0 <= y < 1.0 and 0.0 < w <= 1.0
                    and 0.0 < h <= 1.0 and x + w <= 1.0 and y + h <= 1.0):
                raise ValueError("로고 자리(region)는 0~1 사이, 화면 안에 있어야 합니다")
            cfg["region"] = [round(x, 3), round(y, 3), round(w, 3), round(h, 3)]
        else:
            cfg["region"] = None
    if "schedule" in raw:
        sched = raw["schedule"]
        if not isinstance(sched, dict):
            raise ValueError("검사 시간대(schedule)는 객체 형식입니다")
        cur = cfg["schedule"]
        if "mode" in sched:
            m = str(sched["mode"] or "").strip()
            if m not in LOGO_SCHEDULE_MODES:
                raise ValueError(f"알 수 없는 검사 시간대 방식: {sched['mode']!r} "
                                 "(always·windows·program·epg)")
            cur["mode"] = m
        if "outside" in sched:
            o = str(sched["outside"] or "").strip()
            if o not in LOGO_OUTSIDE:
                raise ValueError(f"알 수 없는 시간대 밖 동작: {sched['outside']!r} (off·warn)")
            cur["outside"] = o
        if "windows" in sched:
            wins = sched["windows"]
            if not isinstance(wins, list):
                raise ValueError("검사 시간대(windows)는 배열이어야 합니다")
            cleaned = []
            for item in wins:
                w = _clean_window(item)
                if w is None:
                    raise ValueError("검사 시간대는 HH:MM~HH:MM 형식이어야 합니다")
                cleaned.append(w)
            if len(cleaned) > 24:
                raise ValueError("검사 시간대는 24개까지만 정할 수 있습니다")
            cur["windows"] = cleaned
        cfg["schedule"] = cur
    return cfg


class YoloLogoBackend:
    """YOLO 로고 검출 — ultralytics가 있고 모델 파일이 있을 때만 동작한다.

    모델은 로고·자막·워터마크를 찾도록 튜닝된 YOLO26n이다. `model`을 직접
    주입하면(시험용 가짜 모델) ultralytics 없이도 돌릴 수 있다.
    """

    def __init__(self, model_path: Path, model=None) -> None:
        self.model_path = Path(model_path)
        self._model = model
        self._logo_id: Optional[int] = None
        self._load_error = ""

    @property
    def available(self) -> bool:
        """지금 바로 검출할 수 있는지 — 모델 파일 + ultralytics + logo 클래스."""
        if self._model is not None:
            return self._logo_id is not None
        if not self.model_path.is_file():
            return False
        try:
            self.load()
        except Exception as exc:                       # noqa: BLE001 — 없으면 그냥 불가
            self._load_error = str(exc)[:200]
            return False
        return self._logo_id is not None

    def load(self) -> None:
        """ultralytics로 모델을 연다 — 실패하면 예외(부르는 쪽이 템플릿으로 물러난다)."""
        if self._model is not None:
            self._resolve_logo_id()
            return
        try:
            from ultralytics import YOLO
        except Exception as exc:
            raise RuntimeError("ultralytics가 설치되어 있지 않습니다"
                               " (pip install ultralytics)") from exc
        if not self.model_path.is_file():
            raise RuntimeError(f"YOLO 로고 모델 파일이 없습니다: {self.model_path}")
        self._model = YOLO(str(self.model_path))
        self._resolve_logo_id()

    def _resolve_logo_id(self) -> None:
        names = getattr(self._model, "names", {}) or {}
        logo_ids = [k for k, v in names.items() if str(v).strip().lower() == "logo"]
        if not logo_ids:
            raise RuntimeError("이 YOLO 모델에는 logo 클래스가 없습니다")
        self._logo_id = int(logo_ids[0])

    def detect(self, frame: np.ndarray, conf: float = 0.25) -> tuple[bool, float]:
        """한 프레임에서 로고 찾기 — (보임, 가장 높은 신뢰도)."""
        if self._model is None:
            self.load()
        if self._logo_id is None:
            self._resolve_logo_id()
        results = self._model.predict(frame, verbose=False, conf=conf)
        best = 0.0
        for res in results or []:
            boxes = getattr(res, "boxes", None)
            if boxes is None:
                continue
            try:
                cls = boxes.cls.tolist()
                cfs = boxes.conf.tolist()
            except Exception:
                continue
            for c, cf in zip(cls, cfs):
                if int(c) == self._logo_id:
                    best = max(best, float(cf))
        return best > 0.0, round(best, 3)


class LogoDetector:
    """채널 한 개의 로고 검출기 — 1초에 한 번만 검사한다(부하 방지).

    update()는 프레임마다 부르되, 내부에서 1초 간격을 두고 실제 검출을 한다.
    그 사이에는 직전 측정값을 그대로 돌려준다. 로고가 안 보인 시간은 마지막으로
    본 시각부터 잰다(처음 검사 전에는 0초 — 시작 직후 오알람 방지).
    """

    CHECK_INTERVAL = 1.0

    def __init__(self, ch: int, logos_dir: Path, models_dir: Path,
                 config: Optional[dict] = None, yolo_backend=None) -> None:
        self.ch = int(ch)
        self.logos_dir = Path(logos_dir)
        self.models_dir = Path(models_dir)
        self.cfg = normalize_logo_config(config)
        self._yolo = yolo_backend
        self._reference: Optional[np.ndarray] = None
        self._reference_name = ""
        self._last_check_ts = -1e9
        self._last_seen_ts: Optional[float] = None
        self._forced_since: Optional[float] = None   # 강제 주입 시작 시각(처음 본 적 없을 때 기준)
        self._last: dict = self._empty_measure()
        self._forced_missing = False

    # ---------------- 설정·참조 로고 ----------------
    def set_config(self, cfg: Optional[dict]) -> None:
        self.cfg = normalize_logo_config(cfg)
        if self.cfg["reference"] != self._reference_name:
            self._reference = None
            self._reference_name = ""

    def reference_path(self) -> Path:
        return self.logos_dir / f"ch{self.ch}.png"

    def has_reference(self) -> bool:
        return self.reference_path().is_file()

    def load_reference(self) -> Optional[np.ndarray]:
        """저장된 참조 로고를 읽는다 — 없거나 깨졌으면 None."""
        if self._reference is not None:
            return self._reference
        path = self.reference_path()
        if not path.is_file():
            return None
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if img is None:
            return None
        self._reference = img
        self._reference_name = path.name
        return img

    def save_reference(self, img: np.ndarray) -> dict:
        """참조 로고 저장 — 템플릿 매칭용으로 320px 이하로 줄여 PNG로 둔다."""
        if img is None or img.size == 0:
            raise ValueError("참조 로고 이미지가 비었습니다")
        h, w = img.shape[:2]
        if w > 320:
            img = cv2.resize(img, (320, max(1, int(h * 320 / w))),
                             interpolation=cv2.INTER_AREA)
        self.logos_dir.mkdir(parents=True, exist_ok=True)
        path = self.reference_path()
        if not cv2.imwrite(str(path), img):
            raise ValueError("참조 로고를 저장하지 못했습니다")
        self._reference = img
        self._reference_name = path.name
        return {"ok": True, "path": str(path), "width": int(img.shape[1]),
                "height": int(img.shape[0])}

    def remove_reference(self) -> bool:
        self._reference = None
        self._reference_name = ""
        try:
            self.reference_path().unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return False

    # ---------------- YOLO 모델 ----------------
    def model_path(self) -> Path:
        return self.models_dir / LOGO_MODEL_FILE

    def model_status(self) -> dict:
        yolo = self._get_yolo()
        status = logo_model_status(self.models_dir)
        status.update({
            "backend": self.cfg["backend"],
            "yolo_available": bool(yolo.available) if yolo is not None else False,
            "reference": self.has_reference(),
            "configured": self.configured,
        })
        return status

    def _get_yolo(self) -> Optional[YoloLogoBackend]:
        if self._yolo is None:
            self._yolo = YoloLogoBackend(self.model_path())
        return self._yolo

    @property
    def configured(self) -> bool:
        """로고 검사가 실제로 동작할 수 있는지 — 참조 로고 또는 YOLO 모델."""
        if self.load_reference() is not None:
            return True
        yolo = self._get_yolo()
        return bool(yolo.available)

    def ensure_model_async(self) -> bool:
        """YOLO 모델 내려받기를 백그라운드에서 시작한다 — 이미 있으면 False."""
        return ensure_logo_model_async(self.models_dir)

    # ---------------- 검출 ----------------
    def set_forced_missing(self, on: bool) -> None:
        """강제 장애 주입(시험) — 켜면 로고가 없는 것으로 본다.

        마지막으로 본 시각은 지우지 않는다 — 주입 전부터 안 보인 시간을
        그대로 이어서 잰다. 로고를 본 적이 없으면 주입을 시작한 시각부터 잰다.
        """
        self._forced_missing = bool(on)
        if not on:
            self._forced_since = None

    def reset(self) -> None:
        """소스가 바뀌면 이전 소스의 로고 측정값을 버린다."""
        self._last_seen_ts = None
        self._forced_since = None
        self._last_check_ts = -1e9
        self._last = self._empty_measure()

    def _empty_measure(self) -> dict:
        return {"logo_seen": False, "logo_score": 0.0, "logo_missing_sec": 0.0,
                "logo_backend": "none", "logo_configured": False}

    def update(self, frame: np.ndarray, ts: float) -> dict:
        """한 프레임 — 1초에 한 번만 실제 검출하고, 그 사이에는 직전 값을 쓴다."""
        if frame is None or frame.size == 0:
            return self._last
        if ts - self._last_check_ts < self.CHECK_INTERVAL and self._last_check_ts > 0:
            # 측정값은 그대로 두되, 안 보인 시간은 지금 시각까지 늘어난다.
            if not self._last["logo_seen"]:
                base = self._last_seen_ts
                if base is None and self._forced_missing:
                    base = self._forced_since
                if base is not None:
                    self._last["logo_missing_sec"] = round(max(0.0, ts - base), 1)
            return self._last
        self._last_check_ts = ts
        seen, score, backend = self._detect(frame)
        if self._forced_missing:
            seen, score, backend = False, 0.0, "forced"
        if seen:
            self._last_seen_ts = ts
            self._forced_since = None
            missing = 0.0
        elif self._last_seen_ts is None:
            if self._forced_missing:
                # 로고를 본 적이 없는데 강제 주입 중 — 주입 시작한 시각부터 잰다.
                if self._forced_since is None:
                    self._forced_since = ts
                missing = max(0.0, ts - self._forced_since)
            else:
                missing = 0.0        # 처음 검사 전 — 시작 직후 오알람 방지
        else:
            missing = max(0.0, ts - self._last_seen_ts)
        self._last = {"logo_seen": bool(seen), "logo_score": round(float(score), 3),
                      "logo_missing_sec": round(missing, 1), "logo_backend": backend,
                      "logo_configured": self.configured}
        return dict(self._last)

    def _detect(self, frame: np.ndarray) -> tuple[bool, float, str]:
        backend = self.cfg["backend"]
        if backend in ("auto", "yolo"):
            yolo = self._get_yolo()
            if yolo.available:
                try:
                    seen, score = yolo.detect(frame)
                    return seen, score, "yolo"
                except Exception:                    # noqa: BLE001 — 템플릿으로 물러난다
                    pass
            elif backend == "yolo":
                self.ensure_model_async()
                return False, 0.0, "yolo-missing"
            elif backend == "auto":
                # YOLO 모델이 아직 없으면 백그라운드로 받아 두기만 한다.
                if not self.model_path().is_file():
                    self.ensure_model_async()
        if backend in ("auto", "template"):
            ref = self.load_reference()
            if ref is not None:
                return (*self._detect_template(frame, ref), "template")
        return False, 0.0, "none"

    def _detect_template(self, frame: np.ndarray, ref: np.ndarray) -> tuple[bool, float]:
        """참조 로고와 화면 비교 — 작은 화면으로 줄여서 빠르게 찾는다."""
        region = self.cfg["region"]
        if region:
            h, w = frame.shape[:2]
            x, y, rw, rh = region
            frame = frame[int(y * h):int((y + rh) * h), int(x * w):int((x + rw) * w)]
        if frame is None or frame.size == 0:
            return False, 0.0
        # 템플릿보다 화면이 작으면 찾을 수 없다.
        fh, fw = frame.shape[:2]
        rh, rw = ref.shape[:2]
        scale = 1.0
        if fw > 640:
            scale = 640.0 / fw
            frame = cv2.resize(frame, (640, max(1, int(fh * scale))),
                               interpolation=cv2.INTER_AREA)
        ref_s = ref
        if scale != 1.0:
            ref_s = cv2.resize(ref, (max(1, int(rw * scale)), max(1, int(rh * scale))),
                               interpolation=cv2.INTER_AREA)
        fh, fw = frame.shape[:2]
        rh, rw = ref_s.shape[:2]
        if rh >= fh or rw >= fw:
            return False, 0.0
        res = cv2.matchTemplate(frame, ref_s, cv2.TM_CCOEFF_NORMED)
        _, score, _, _ = cv2.minMaxLoc(res)
        return bool(score >= self.cfg["threshold"]), round(float(score), 3)
