#!/usr/bin/env python3
"""
make_covers.py — generate a cover.jpg for every iMicobo song from its title.

Scans beta/songs/<id>/ folders. For each, reads the display title
(title.txt, else the "song" field in pitch.json, else the folder name),
and writes a square cover.jpg with a title-derived gradient + the title text.

Deterministic: the same title always gets the same colours, so covers are
stable across re-runs. Re-run any time; use --force to overwrite existing covers.

Usage:
    python3 tools/make_covers.py                 # from the project root
    python3 tools/make_covers.py --songs beta/songs --size 800 --force
"""
import os, sys, json, glob, hashlib, colorsys, argparse, math
from PIL import Image, ImageDraw, ImageFont, ImageFilter

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",   # macOS
    "/Library/Fonts/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",                         # Windows
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

def find_font():
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None

def title_for(folder):
    t = os.path.join(folder, "title.txt")
    if os.path.exists(t):
        s = open(t, encoding="utf-8").read().strip()
        if s:
            return s
    pj = os.path.join(folder, "pitch.json")
    if os.path.exists(pj):
        try:
            d = json.load(open(pj, encoding="utf-8"))
            if isinstance(d, dict) and d.get("song"):
                return str(d["song"]).strip()
        except Exception:
            pass
    return os.path.basename(folder).replace("_", " ").title()

def hsv(h, s, v):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return (int(r * 255), int(g * 255), int(b * 255))

def palette(title):
    """Two pleasant, title-derived colours for a diagonal gradient."""
    h = int(hashlib.sha1(title.encode("utf-8")).hexdigest(), 16)
    base = (h % 360) / 360.0
    spread = 0.10 + ((h >> 9) % 18) / 100.0          # 0.10–0.28 hue apart
    c1 = hsv(base,            0.62, 0.95)
    c2 = hsv(base + spread,   0.78, 0.55)
    return c1, c2

def gradient(size, c1, c2):
    """Diagonal gradient, drawn small then upscaled (fast + smooth)."""
    small = 64
    g = Image.new("RGB", (small, small))
    px = g.load()
    for y in range(small):
        for x in range(small):
            t = (x + y) / (2 * (small - 1))
            px[x, y] = (
                int(c1[0] + (c2[0] - c1[0]) * t),
                int(c1[1] + (c2[1] - c1[1]) * t),
                int(c1[2] + (c2[2] - c1[2]) * t),
            )
    return g.resize((size, size), Image.BICUBIC)

def soft_circles(img, title):
    """A few translucent circles for depth — positions derived from the title."""
    h = int(hashlib.sha1(("c" + title).encode()).hexdigest(), 16)
    size = img.size[0]
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for i in range(3):
        hh = h >> (i * 7)
        r = size * (0.22 + (hh % 20) / 100.0)
        cx = size * ((hh >> 5) % 100) / 100.0
        cy = size * ((hh >> 11) % 100) / 100.0
        a = 22 + (hh % 18)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, a))
    layer = layer.filter(ImageFilter.GaussianBlur(size // 40))
    img.paste(layer, (0, 0), layer)

def draw_equalizer(img, c):
    """A subtle equalizer motif along the bottom."""
    size = img.size[0]
    d = ImageDraw.Draw(img, "RGBA")
    bars = 13
    gap = size * 0.012
    bw = (size - gap * (bars + 1)) / bars
    base = size * 0.995
    for i in range(bars):
        x = gap + i * (bw + gap)
        hh = (math.sin(i * 1.3) * 0.5 + 0.5) * size * 0.16 + size * 0.03
        d.rounded_rectangle([x, base - hh, x + bw, base], radius=bw / 3,
                            fill=(255, 255, 255, 46))

def fit_text(draw, text, font_path, max_w, max_h, start):
    """Largest font size (<= start) at which wrapped text fits the box; returns (font, lines)."""
    size = start
    while size >= 18:
        font = ImageFont.truetype(font_path, size)
        words, lines, cur = text.split(), [], ""
        for w in words:
            trial = (cur + " " + w).strip()
            if draw.textlength(trial, font=font) <= max_w:
                cur = trial
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        lh = font.getbbox("Ay")[3] - font.getbbox("Ay")[1]
        total = len(lines) * lh * 1.12
        if total <= max_h and all(draw.textlength(l, font=font) <= max_w for l in lines):
            return font, lines, lh
        size -= 4
    return ImageFont.truetype(font_path, 18), [text], 22

def make_cover(title, size, font_path):
    c1, c2 = palette(title)
    img = gradient(size, c1, c2)
    soft_circles(img, title)
    draw_equalizer(img, c2)
    # bottom scrim so text is always legible
    scrim = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ds = ImageDraw.Draw(scrim)
    for y in range(size):
        if y > size * 0.45:
            a = int(150 * (y - size * 0.45) / (size * 0.55))
            ds.line([(0, y), (size, y)], fill=(0, 0, 0, min(150, a)))
    img.paste(scrim, (0, 0), scrim)
    # title
    d = ImageDraw.Draw(img)
    margin = int(size * 0.08)
    font, lines, lh = fit_text(d, title, font_path, size - 2 * margin,
                               size * 0.42, int(size * 0.16))
    total = len(lines) * lh * 1.12
    y = size - margin - total
    for ln in lines:
        w = d.textlength(ln, font=font)
        x = margin
        d.text((x + 2, y + 2), ln, font=font, fill=(0, 0, 0, 160))   # shadow
        d.text((x, y), ln, font=font, fill=(255, 255, 255))
        y += lh * 1.12
    # little brand tag
    try:
        tag = ImageFont.truetype(font_path, int(size * 0.032))
        d.text((margin, margin), "iMicobo", font=tag, fill=(255, 255, 255, 210))
    except Exception:
        pass
    return img

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--songs", default="beta/songs", help="path to the songs folder")
    ap.add_argument("--size", type=int, default=800, help="cover size in px (square)")
    ap.add_argument("--force", action="store_true", help="overwrite existing cover.jpg")
    ap.add_argument("--name", default="cover.jpg", help="output filename per folder")
    args = ap.parse_args()

    font_path = find_font()
    if not font_path:
        print("No bold TTF font found. Install DejaVu/Liberation fonts, or edit FONT_CANDIDATES.")
        sys.exit(1)

    folders = sorted(d for d in glob.glob(os.path.join(args.songs, "*")) if os.path.isdir(d))
    if not folders:
        print(f"No song folders under {args.songs!r}. Run from the project root or pass --songs.")
        sys.exit(1)

    made = skipped = 0
    for folder in folders:
        out = os.path.join(folder, args.name)
        if os.path.exists(out) and not args.force:
            skipped += 1
            continue
        title = title_for(folder)
        img = make_cover(title, args.size, font_path)
        img.save(out, "JPEG", quality=88)
        print(f"  ✓ {os.path.basename(folder):30s} → {args.name}   ({title})")
        made += 1
    print(f"\nDone. {made} cover(s) created, {skipped} skipped (already had one; use --force to redo).")

if __name__ == "__main__":
    main()
