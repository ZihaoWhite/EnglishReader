#!/usr/bin/env python3
"""EnglishReader 桌面资源生成器（无网络依赖，纯 PIL 程序化绘制）。

产物：
1. assets/icon_1024.png        —— 应用图标母版（1024x1024）
2. assets/AppIcon.icns         —— macOS .app 专属图标（由 icon_1024.png 派生）
3. assets/dmg_background.png   —— DMG 安装镜像背景（1320x840 = 660x420 @2x）

用法：python3 scripts/make_assets.py
说明：若 assets/AppIcon.icns 已存在则跳过 icns 重建（--force 可强制）。
"""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def lerp(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))


def quad_points(p0, p1, p2, n=64):
    """二次贝塞尔曲线采样点（PIL 无原生曲线，用多边形逼近）。"""
    pts = []
    for i in range(n + 1):
        t = i / n
        x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0]
        y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1]
        pts.append((x, y))
    return pts


def rounded_mask(size: int, radius: int, ss: int = 4) -> Image.Image:
    """抗锯齿圆角矩形蒙版（supersample 后缩小）。"""
    m = Image.new("L", (size * ss, size * ss), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size * ss - 1, size * ss - 1], radius=radius * ss, fill=255)
    return m.resize((size, size), Image.LANCZOS)


# ---------------------------------------------------------------------------
# 1. 应用图标：1024x1024，squircle + 靛蓝渐变 + 摊开书本 + 金色高亮笔触
# ---------------------------------------------------------------------------
def build_icon() -> Image.Image:
    SIZE = 1024
    SS = 4                       # 4x 超采样，保证边缘与曲线平滑
    S = SIZE * SS

    # ---- 渐变底：靛蓝 → 深蓝（垂直） ----
    top, bottom = (86, 78, 226), (28, 70, 198)
    grad_mask = Image.linear_gradient("L").resize((SIZE, SIZE), Image.LANCZOS)
    base = Image.new("RGB", (SIZE, SIZE), bottom)
    top_img = Image.new("RGB", (SIZE, SIZE), top)
    icon = Image.composite(top_img, base, grad_mask).convert("RGBA")

    # ---- 4x 绘制层：书本与笔触 ----
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    def sc(v):                   # 1024 坐标 → 4x 坐标
        return v * SS

    # 书本投影（椭圆 + 高斯模糊）
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.ellipse([sc(202), sc(640), sc(822), sc(740)], fill=(10, 12, 40, 90))
    shadow = shadow.filter(ImageFilter.GaussianBlur(sc(26)))
    layer.alpha_composite(shadow)

    # 书页几何（1024 坐标系 → 内部统一放大 SS 倍）：左右两页于书脊汇合，页缘微弯
    spine_x = 512
    def page_points(mirror: bool, dy: float = 0):
        def mx(x): return (1024 - x) if mirror else x
        outer_top = (mx(246), 372 + dy)
        outer_bottom = (mx(246), 648 + dy)
        spine_top = (mx(spine_x), 408 + dy)
        spine_bottom = (mx(spine_x), 668 + dy)
        pts = []
        pts += [(sc(outer_top[0]), sc(outer_top[1]))]
        pts += quad_points((sc(outer_top[0]), sc(outer_top[1])),
                           (sc(mx(368)), sc(340 + dy)),
                           (sc(spine_top[0]), sc(spine_top[1])))            # 顶缘上弓
        pts += quad_points((sc(spine_top[0]), sc(spine_top[1])),
                           (sc(mx(spine_x)), sc(546 + dy)),
                           (sc(spine_bottom[0]), sc(spine_bottom[1])))      # 书脊内凹
        pts += quad_points((sc(spine_bottom[0]), sc(spine_bottom[1])),
                           (sc(mx(368)), sc(676 + dy)),
                           (sc(outer_bottom[0]), sc(outer_bottom[1])))      # 底缘微弯
        return pts

    # 页层叠（下层稍厚、色深 → 立体感）
    under = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ud = ImageDraw.Draw(under)
    for mirror in (False, True):
        ud.polygon(page_points(mirror, dy=12), fill=(206, 203, 193, 255))
    layer.alpha_composite(under)

    # 页面主体（暖白）
    pages = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pages)
    for mirror in (False, True):
        pd.polygon(page_points(mirror), fill=(252, 251, 247, 255))
        # 书脊阴影（贴书脊一侧的半透明窄条，加深中缝立体感）
        sx = sc((1024 - spine_x) if mirror else spine_x)
        direction = -1 if mirror else 1
        pd.polygon(
            [(sx, sc(408)), (sx + direction * sc(26), sc(402)),
             (sx + direction * sc(26), sc(672)), (sx, sc(668))],
            fill=(120, 122, 132, 46),
        )
    layer.alpha_composite(pages)

    # 页面文字线（浅灰圆头短线，模拟正文行）
    lines = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lines)
    y_rows = [462, 502, 542, 582]
    for y in y_rows:
        # 左页
        ld.rounded_rectangle([sc(288), sc(y), sc(462), sc(y + 9)], radius=sc(4), fill=(154, 158, 168, 120))
        # 右页（最下一条更短，收尾感）
        w = 745 if y != 582 else 700
        ld.rounded_rectangle([sc(560), sc(y), sc(w), sc(y + 9)], radius=sc(4), fill=(154, 158, 168, 120))
    layer.alpha_composite(lines)

    # 金色高亮笔触：右页一条上扬的荧光划线（圆头 + 轻微透明）
    hl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hl)
    hd.line([sc(556), sc(508), sc(770), sc(462)], fill=(245, 197, 24, 235), width=sc(38))
    r = sc(19)
    for cx, cy in ((sc(556), sc(508)), (sc(770), sc(462))):
        hd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(245, 197, 24, 235))
    # 笔触上的高光细线，增强“湿墨”质感
    hd.line([sc(566), sc(501), sc(758), sc(459)], fill=(255, 235, 150, 120), width=sc(8))
    layer.alpha_composite(hl)

    icon.alpha_composite(layer.resize((SIZE, SIZE), Image.LANCZOS))

    # ---- 顶部柔光（ glossy 高光） ----
    gloss = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gloss)
    gd.ellipse([-280, -560, SIZE + 280, 330], fill=(255, 255, 255, 46))
    gloss = gloss.filter(ImageFilter.GaussianBlur(90))
    icon.alpha_composite(gloss)

    # ---- 裁切为 squircle + 内缘描边 ----
    mask = rounded_mask(SIZE, 232)
    out = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    out.paste(icon, (0, 0), mask)

    edge = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ed = ImageDraw.Draw(edge)
    ed.rounded_rectangle([2, 2, SIZE - 3, SIZE - 3], radius=230, outline=(255, 255, 255, 70), width=2)
    out.alpha_composite(Image.composite(edge, Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0)), mask))

    return out


def build_icns(force: bool = False) -> None:
    """由 1024 母版派生 Apple Iconset 并编译 .icns（依赖 macOS sips / iconutil）。"""
    icns = ASSETS / "AppIcon.icns"
    if icns.exists() and not force:
        print(f"  · 跳过 {icns.name}（已存在，--force 可重建）")
        return

    iconset = ASSETS / "AppIcon.iconset"
    iconset.mkdir(parents=True, exist_ok=True)
    master = ASSETS / "icon_1024.png"
    specs = [
        ("icon_16x16.png", 16), ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32), ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128), ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256), ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512), ("icon_512x512@2x.png", 1024),
    ]
    for name, px in specs:
        subprocess.run(
            ["sips", "-z", str(px), str(px), str(master), "--out", str(iconset / name)],
            check=True, capture_output=True,
        )
    subprocess.run(
        ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
        check=True, capture_output=True,
    )
    print(f"  · 已生成 {icns}")


# ---------------------------------------------------------------------------
# 2. DMG 背景：1320x840（660x420 @2x），对角柔光渐变 + 极淡装饰圆
# ---------------------------------------------------------------------------
def build_dmg_background() -> None:
    W, H = 1320, 840
    c0, c1 = (251, 251, 249), (211, 226, 245)
    img = Image.new("RGB", (W, H))
    px = img.load()
    for y in range(H):
        ry = y / H
        for x in range(W):
            t = min(1.0, max(0.0, x / W * 0.55 + ry * 0.45))
            px[x, y] = lerp(c0, c1, t)

    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.ellipse([-320, -420, 560, 420], fill=(255, 255, 255, 46))          # 左上高光
    od.ellipse([880, 420, 1720, 1160], fill=(176, 200, 236, 52))          # 右下淡蓝
    od.ellipse([1060, -220, 1520, 220], fill=(255, 255, 255, 34))         # 右上点缀
    overlay = overlay.filter(ImageFilter.GaussianBlur(110))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    img.save(ASSETS / "dmg_background.png", "PNG")
    print(f"  · 已生成 {ASSETS / 'dmg_background.png'}")


def main() -> int:
    force = "--force" in sys.argv
    ASSETS.mkdir(parents=True, exist_ok=True)

    print("==> 生成应用图标")
    icon = build_icon()
    icon.save(ASSETS / "icon_1024.png", "PNG")
    print(f"  · 已生成 {ASSETS / 'icon_1024.png'}")
    build_icns(force=force)

    print("==> 生成 DMG 背景")
    build_dmg_background()

    print("✅ 资源生成完毕")
    return 0


if __name__ == "__main__":
    sys.exit(main())
