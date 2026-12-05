#!/usr/bin/env python3
"""8채널 시연용 합성 테스트 영상 생성기 (PIL 렌더 + ffmpeg 인코딩).

사용자가 지정한 실제 감시 입력 8개를 기준으로 만든다.

  CH1 SBS NET main · CH2 Master SW 출력 · CH3 EMER OUT · CH4 VANC MAIN
  CH5 VANC SUB · CH6 라우드니스 main · CH7 라우드니스 SUB · CH8 MUX OUT

640x360 / 15fps / 40초 H.264 MP4. 이 환경의 ffmpeg 정적 빌드에는 drawtext가 없어
프레임을 PIL로 직접 그려 rawvideo 파이프로 넘긴다. 오디오는 약 -24 LUFS의 톤,
CH6·CH7은 화면에 라이브 오디오 미터를 그려 라우드니스 계통임을 알아보게 했다.
CH4·CH5는 초마다 바뀌는 자막 스트립을 넣어 자막 데이터 감시를 시험할 수 있다.
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "samples"
sys.path.insert(0, str(HERE.parent))
from sdi_monitor.sysenv import korean_font_candidates  # noqa: E402

FONT_PATH = os.environ.get("SDI_MONITOR_FONT") or next(
    (f for f in korean_font_candidates() if Path(f).exists()),
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf")

W, H, FPS, DUR = 640, 360, 15, 40
TONE_AMP = 0.07  # 두 채널 합산 시 약 -24 LUFS

# (파일명, 배지, 제목, 부제, 톤Hz, 화면 종류, 강조색)
CHANNELS = [
    ("ch1", "CH1", "SBS NET main", "수신 MAIN · SBS NET → 조정실", 1000, "receive", (61, 220, 132)),
    ("ch2", "CH2", "Master SW 출력", "MAESTRO HD · PGM W/MONITOR · DSK-2 OUT", 1000, "bars", (97, 190, 255)),
    ("ch3", "CH3", "EMER OUT", "예비 계통 · EMG SW → HD F/S-9", 800, "emer", (255, 196, 90)),
    ("ch4", "CH4", "VANC MAIN", "자막 MAIN · VANC Ins 1:2 (CAPTION INSERT)", 1000, "vancmain", (140, 200, 255)),
    ("ch5", "CH5", "VANC SUB", "자막 SUB · VANC 예비 인서터", 1200, "vancsub", (150, 230, 210)),
    ("ch6", "CH6", "라우드니스 main", "오디오 MAIN · ACO 2X1 · LUFS 감시", 1000, "loudmain", (255, 170, 120)),
    ("ch7", "CH7", "라우드니스 SUB", "오디오 SUB · 예비 계통 · LUFS 감시", 640, "loudsub", (200, 170, 255)),
    ("ch8", "CH8", "MUX OUT", "최종 출력 · DMUX-1:2 → 인코더 입력", 1000, "mux", (255, 120, 120)),
]

BARS = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0), (255, 0, 255), (255, 0, 0), (0, 0, 255)]


def ffmpeg_bin() -> str:
    for cand in (
        os.environ.get("SDI_MONITOR_FFMPEG"),
        str(HERE.parent.parent.parent / ".tools" / "ffmpeg"),
        shutil.which("ffmpeg"),
    ):
        if cand and Path(cand).exists():
            return cand
    raise SystemExit("ffmpeg를 찾지 못했습니다. SDI_MONITOR_FFMPEG로 경로를 지정하세요.")


_font_cache: dict[int, ImageFont.FreeTypeFont] = {}


def font(size: int) -> ImageFont.FreeTypeFont:
    if size not in _font_cache:
        _font_cache[size] = ImageFont.truetype(FONT_PATH, size)
    return _font_cache[size]


def vertical_gradient(top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    a = np.zeros((H, W, 3), dtype=np.uint8)
    for y in range(H):
        k = y / max(H - 1, 1)
        a[y, :, :] = np.array(top) * (1 - k) + np.array(bottom) * k
    return Image.fromarray(a)


def bars_image() -> Image.Image:
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for i, c in enumerate(BARS):
        d.rectangle([i * W / 7, 0, (i + 1) * W / 7, H * 0.72], fill=c)
    d.rectangle([0, H * 0.72, W, H], fill=(18, 18, 18))
    for i, c in enumerate([(0, 0, 255), (0, 0, 0), (255, 0, 255), (0, 0, 0), (0, 255, 255), (0, 0, 0), (255, 255, 255)]):
        d.rectangle([i * W / 7, H * 0.72, (i + 1) * W / 7, H * 0.78], fill=c)
    return img


def receive_image(t: float) -> Image.Image:
    img = vertical_gradient((10, 26, 34), (4, 10, 16))
    d = ImageDraw.Draw(img)
    d.rectangle([W - 150, 70, W - 20, 120], fill=(10, 60, 45), outline=(61, 220, 132), width=2)
    d.text((W - 140, 82), "SBS NET", font=font(24), fill=(140, 255, 200))
    for i in range(9):
        y = 190 + i * 14
        w = 180 + 120 * math.sin(t * 1.4 + i * 0.5)
        d.rectangle([40, y, 40 + w, y + 5], fill=(30, 90, 110))
    d.text((40, 140), "RECEIVE  MAIN", font=font(22), fill=(190, 235, 255))
    return img


def emer_image(t: float) -> Image.Image:
    img = Image.new("RGB", (W, H), (34, 26, 12))
    d = ImageDraw.Draw(img)
    for i in range(-H, W, 46):
        d.line([(i + int(t * 20) % 46, 0), (i + H + int(t * 20) % 46, H)], fill=(58, 44, 18), width=10)
    d.rectangle([0, 70, W, 130], fill=(20, 16, 8))
    d.text((24, 84), "EMERGENCY  OUT", font=font(26), fill=(255, 196, 90))
    x = int((t * 100) % (W - 100))
    d.rectangle([x, 230, x + 90, 280], fill=(255, 196, 90))
    return img


def vanc_image(t: float, main: bool) -> Image.Image:
    img = vertical_gradient((26, 52, 84) if main else (16, 52, 48), (8, 14, 24))
    d = ImageDraw.Draw(img)
    d.text((40, 140), "CAPTION / VANC", font=font(24), fill=(200, 230, 255))
    d.rectangle([0, 292, W, H], fill=(0, 0, 0))
    name = "VANC MAIN" if main else "VANC SUB"
    d.text((16, 300), f"{name}  {int(t) % 60:02d}  ·  자막 데이터 OK", font=font(19),
           fill=(255, 255, 255) if main else (170, 255, 225))
    return img


def loud_image(t: float, sub: bool) -> Image.Image:
    img = Image.new("RGB", (W, H), (18, 20, 24) if not sub else (16, 22, 20))
    d = ImageDraw.Draw(img)
    d.text((30, 96), "AUDIO  LOUDNESS", font=font(22), fill=(230, 220, 255) if sub
           else (255, 210, 180))
    base = 300
    for ch, (x, col) in enumerate([(60, (61, 220, 132)), (110, (61, 220, 132))]):
        d.rectangle([x - 4, 120, x + 34, base], outline=(60, 70, 80))
        level = 0.55 + 0.22 * math.sin(t * 3.1 + ch * 1.2) + 0.08 * math.sin(t * 11 + ch)
        hgt = int((base - 124) * level)
        for seg in range(int(hgt / 12)):
            y = base - 4 - seg * 12
            c = col if seg < 11 else (255, 200, 60) if seg < 13 else (255, 80, 70)
            d.rectangle([x, y, x + 30, y + 8], fill=c)
        d.text((x - 2, base + 8), "LR"[ch], font=font(14), fill=(160, 180, 200))
    lufs = -24 + 1.6 * math.sin(t * 0.7)
    d.text((200, 150), f"{lufs:0.1f} LUFS", font=font(30), fill=(255, 235, 190))
    d.text((200, 196), "TARGET -24.0  ±2", font=font(16), fill=(150, 170, 190))
    d.text((200, 240), "MAIN" if not sub else "SUB", font=font(18),
           fill=(255, 200, 150) if not sub else (190, 170, 255))
    return img


def mux_image(t: float) -> Image.Image:
    img = Image.new("RGB", (W, H), (10, 12, 16))
    d = ImageDraw.Draw(img)
    for i in range(7):
        d.rectangle([i * W / 7, 250, (i + 1) * W / 7, 300], fill=BARS[i])
    d.text((30, 120), "MUX OUT  ·  ON AIR", font=font(26), fill=(255, 220, 220))
    d.text((30, 170), "최종 출력 (인코더 입력)", font=font(18), fill=(200, 200, 220))
    x = int((t * 130) % (W + 120)) - 60
    d.rectangle([x, 250, x + 40, 300], fill=(255, 255, 255))
    return img


def render(idx: int, badge: str, title: str, sub: str, look: str,
           accent: tuple[int, int, int], t: float, frame_no: int) -> Image.Image:
    """감시 UI가 배지·이름·타임코드를 덧그리므로 영상에는 넣지 않는다(실제 SDI 피드와 같게)."""
    if look == "bars":
        img = bars_image()
    elif look == "receive":
        img = receive_image(t)
    elif look == "emer":
        img = emer_image(t)
    elif look == "vancmain":
        img = vanc_image(t, True)
    elif look == "vancsub":
        img = vanc_image(t, False)
    elif look == "loudmain":
        img = loud_image(t, False)
    elif look == "loudsub":
        img = loud_image(t, True)
    else:
        img = mux_image(t)

    # 프리즈 오검출 방지용 움직임: 화면을 가로지르는 밝은 띠 + 작은 이동 마커.
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d0 = ImageDraw.Draw(ov)
    x = int((t * 95) % (W + 160)) - 80
    d0.rectangle([x, 0, x + 46, H], fill=(255, 255, 255, 34))
    x2 = int((t * 150) % (W + 80)) - 40
    d0.rectangle([x2, H - 96, x2 + 26, H - 66], fill=(255, 255, 255, 150))
    y = int((t * 70) % (H + 90)) - 45
    d0.rectangle([0, y, W, y + 28], fill=(255, 255, 255, 22))
    img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    ff = ffmpeg_bin()
    frames_total = FPS * DUR
    for idx, (name, badge, title, sub, hz, look, accent) in enumerate(CHANNELS):
        target = OUT / f"{name}.mp4"
        audio = (f"aevalsrc={TONE_AMP}*sin(2*PI*{hz}*t)|{TONE_AMP}*sin(2*PI*{hz}*t)"
                 f":s=48000:d={DUR}")
        cmd = [
            ff, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
            "-f", "lavfi", "-i", audio,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", "-pix_fmt", "yuv420p",
            "-g", str(FPS), "-r", str(FPS), "-c:a", "aac", "-b:a", "128k",
            "-shortest", "-movflags", "+faststart", str(target),
        ]
        print("·", name, title, "생성 중…", flush=True)
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        assert p.stdin is not None
        for n in range(frames_total):
            img = render(idx, badge, title, sub, look, accent, n / FPS, n)
            p.stdin.write(img.tobytes())
        p.stdin.close()
        if p.wait() != 0:
            raise SystemExit(f"{name} 인코딩 실패")
        print("  ", target.name, f"{target.stat().st_size/1e6:.1f} MB")


if __name__ == "__main__":
    sys.exit(main())
