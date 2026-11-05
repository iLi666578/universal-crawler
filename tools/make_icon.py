"""生成应用图标 assets/app.ico。

改了配色重新跑一遍即可：python tools/make_icon.py
"""

from __future__ import annotations

import os

from PIL import Image, ImageDraw

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE, "assets", "app.ico")

BG = (15, 110, 86, 255)      # 和界面主色一致
FG = (255, 255, 255, 240)
S = 1024                      # 先画大图再缩，边缘才干净


def build() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, S - 1, S - 1], radius=int(S * 0.23), fill=BG)

    full = int(S * 0.50)
    bar_h = int(S * 0.068)
    x0 = (S - full) // 2
    gap = int(S * 0.125)

    widths = [1.0, 0.62, 0.84]
    top = int(S * 0.335)
    for index, ratio in enumerate(widths):
        y = top + index * gap
        width = int(full * ratio)
        draw.rounded_rectangle(
            [x0, y, x0 + width, y + bar_h],
            radius=bar_h // 2,
            fill=FG,
        )
    return img


def main() -> None:
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    img = build()
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(OUT, format="ICO", sizes=sizes)
    print("已生成", OUT, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    main()
