"""frontend/src/app/favicon.ico 만들기 (https://github.com/reddol18/docflow/issues/36).

icon.svg와 같은 도형(32 격자: slate-800 둥근 사각형 rx 6, 흰 D — 바깥 반지름 10, 안쪽 반지름 6)을
크게 그려 줄여서 16·32·48px를 한 .ico에 담는다. svg를 못 읽는 브라우저용.

실행 (어느 폴더에서든 — 출력 경로는 이 파일 기준. Pillow 판을 고정해야 같은 바이트가 나온다):
    uv run --no-project --with pillow==13.0.0 python -I frontend/scripts/make_favicon.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

BG = (0x1E, 0x29, 0x3B, 255)  # Tailwind slate-800 — icon.svg와 같은 색
FG = (255, 255, 255, 255)
SCALE = 16  # 32 격자 x16 = 512px에 그려서 줄인다
SIZES = (16, 32, 48)
OUT = Path(__file__).resolve().parents[1] / "src" / "app" / "favicon.ico"


def draw_master() -> Image.Image:
    s = SCALE
    img = Image.new("RGBA", (32 * s, 32 * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, 32 * s - 1, 32 * s - 1), radius=6 * s, fill=BG)
    # D 바깥: 세로 막대(x 8~16, y 6~26) + 중심 (16,16) 반지름 10 오른쪽 반원 — 짝수 좌표라 16px에서 픽셀에 맞는다
    d.rectangle((8 * s, 6 * s, 16 * s, 26 * s - 1), fill=FG)
    d.pieslice((6 * s, 6 * s, 26 * s - 1, 26 * s - 1), -90, 90, fill=FG)
    # D 안쪽 구멍: x 12~16 + 반지름 6 반원 (획 굵기 4 = 16px에서 2px)
    d.rectangle((12 * s, 10 * s, 16 * s, 22 * s - 1), fill=BG)
    d.pieslice((10 * s, 10 * s, 22 * s - 1, 22 * s - 1), -90, 90, fill=BG)
    return img


def main() -> None:
    master = draw_master()
    images = [master.resize((n, n), Image.Resampling.LANCZOS) for n in SIZES]
    # ICO 저장은 기준 그림보다 큰 크기를 버리므로 가장 큰 것을 기준으로, 나머지는 미리 줄인 그림을 그대로 쓴다
    images[-1].save(OUT, format="ICO", sizes=[(n, n) for n in SIZES], append_images=images[:-1])
    print(f"wrote {OUT} sizes={SIZES}")


if __name__ == "__main__":
    main()
