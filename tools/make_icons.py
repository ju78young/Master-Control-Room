"""앱 아이콘 만들기 — 원본 PNG(투명 배경 없음) → 파비콘·윈도우 .ico·맥 .icns.

    python3 tools/make_icons.py 원본아이콘.png

원본은 둥근 네모 타일이 **흰 배경(아주 옅은 회색 그라데이션 + 그림자)** 위에 그려진
1024×1024 그림이다. 앱 아이콘은 바탕화면·작업 표시줄·독의 배경색이 제각각이므로
바깥 배경을 투명하게 지우고, 타일의 둥근 모서리는 그대로 살린다.

투명 처리 방법
  1) 밝기 150 미만 = 타일의 본체로 본다(금속 테두리는 밝아서 빠진다).
  2) 남은 테두리(밝은 베벨)를 포함하도록 3px 부풀린다(MaxFilter).
     · 205 같은 높은 기준으로 잡으면 그림자(205~225)까지 들어와 흰 테가 남는다.
  3) 바깥에서 채우기(flood fill)를 해서 '테두리 밖'만 투명으로 만든다.
     → 그림자와 흰 배경은 지워지고, 타일 안의 밝은 글자(SDI)는 남는다.
  4) 1px 줄이고(MinFilter) 0.5px 흐리게 해 계단·번짐을 없앤다(안티에일리어싱).

결과물
  static/favicon.ico (16·32·48) · static/favicon-192.png · static/apple-touch-icon.png(180)
  packaging/icons/SDI_Monitor.ico (16·24·32·48·64·128·256)
  packaging/icons/SDI_Monitor.icns (16·32·64·128·256·512·1024)
  packaging/icons/icon-1024.png (투명 배경 원본 — 문서·릴리즈 노트용)
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
SRC_DEFAULT = Path("/workspace/downloads/sdi_monitor_icon_new.png")

DARK_LEVEL = 150          # 이보다 어두우면 타일 본체(테두리 베벨은 밝아서 빠진다)
GROW_PX = 3               # 밝은 금속 베벨까지 포함하도록 부풀린다
SHRINK_PX = 1             # 부풀린 만큼 1px 되돌려 흰 테를 남기지 않는다
PAD_RATIO = 0.03          # 투명 캔버스 여백(긴 변 기준)


def tile_alpha(img: Image.Image) -> Image.Image:
    """둥근 네모 타일만 남긴 알파(0/255) — 바깥 흰 배경·그림자를 지운다."""
    gray = img.convert("L")
    mask = gray.point(lambda v: 255 if v < DARK_LEVEL else 0)
    mask = mask.filter(ImageFilter.MaxFilter(GROW_PX * 2 + 1))     # 밝은 베벨 흡수

    # 바깥에서 채우기 — 테두리 밖(배경·그림자)을 '구멍'으로 표시한다
    inv = mask.point(lambda v: 255 if v == 0 else 0)
    ImageDraw.floodfill(inv, (0, 0), 128, thresh=8)
    outside = inv.point(lambda v: 255 if v == 128 else 0)

    alpha = outside.point(lambda v: 0 if v else 255)
    if SHRINK_PX:
        alpha = alpha.filter(ImageFilter.MinFilter(SHRINK_PX * 2 + 1))
    # 모서리 계단 제거 — 살짝 흐리게(과하면 테두리가 번져 보인다)
    alpha = alpha.filter(ImageFilter.GaussianBlur(0.5))
    return alpha


def square_icon(img: Image.Image, alpha: Image.Image, size: int) -> Image.Image:
    """투명 여백을 주고 정사각 캔버스에 앉힌 아이콘 한 장."""
    bbox = alpha.getbbox()
    art = img.convert("RGBA").crop(bbox)
    art.putalpha(alpha.crop(bbox))
    w, h = art.size
    long_side = max(w, h)
    canvas_side = int(round(long_side * (1 + PAD_RATIO * 2)))
    canvas = Image.new("RGBA", (canvas_side, canvas_side), (0, 0, 0, 0))
    canvas.paste(art, ((canvas_side - w) // 2, (canvas_side - h) // 2), art)
    return canvas.resize((size, size), Image.LANCZOS)


def main(argv: list[str]) -> int:
    src = Path(argv[1]) if len(argv) > 1 else SRC_DEFAULT
    img = Image.open(src).convert("RGB")
    alpha = tile_alpha(img)
    bbox = alpha.getbbox()
    print(f"원본 {img.size} · 타일 영역 {bbox}")

    master = square_icon(img, alpha, 1024)          # 이후 모든 크기의 기준
    static = ROOT / "static"
    icons = ROOT / "packaging" / "icons"
    icons.mkdir(parents=True, exist_ok=True)

    master.save(icons / "icon-1024.png")
    master.resize((180, 180), Image.LANCZOS).save(static / "apple-touch-icon.png")
    master.resize((192, 192), Image.LANCZOS).save(static / "favicon-192.png")
    master.resize((512, 512), Image.LANCZOS).save(static / "icon-512.png")

    # 브라우저 탭 파비콘 — 작은 크기는 살짝 선명하게
    master.resize((48, 48), Image.LANCZOS).save(
        static / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])

    # 윈도우 실행 파일·설치 관리자 아이콘
    win_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master.save(icons / "SDI_Monitor.ico", sizes=win_sizes)

    # 맥 .app 아이콘 (16~1024)
    icns_sizes = [(16, 16), (32, 32), (64, 64), (128, 128), (256, 256), (512, 512), (1024, 1024)]
    master.save(icons / "SDI_Monitor.icns", sizes=icns_sizes)

    for p in (icons / "icon-1024.png", static / "favicon.ico", icons / "SDI_Monitor.ico",
              icons / "SDI_Monitor.icns", static / "favicon-192.png",
              static / "apple-touch-icon.png", static / "icon-512.png"):
        print(f"  {p.relative_to(ROOT)}  {p.stat().st_size / 1024:.1f}KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
