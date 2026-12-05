"""
video_maker.py — turn an article image + title into a short Instagram-style video.

Pipeline (100% free, no API keys):
  1. PIL draws the title over a cropped, square, bottom-gradient version of the image.
  2. ffmpeg (bundled via imageio-ffmpeg) applies a gentle Ken-Burns zoom and
     encodes an ~8s H.264 MP4 at 1080x1080.

If no image is available it builds a clean text card on a dark background.
"""
import os
import subprocess
import textwrap
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

FONT_CANDIDATES = [
    str(Path(__file__).resolve().parent / "DejaVuSans-Bold.ttf"),  # bundled (works on any server)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def _load_font(size: int) -> ImageFont.ImageFont:
    for c in FONT_CANDIDATES:
        if os.path.exists(c):
            try:
                return ImageFont.truetype(c, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _wrap(title: str, width: int = 22) -> list:
    lines = []
    for para in (title or "").split("\n"):
        wrapped = textwrap.wrap(para, width)
        lines.extend(wrapped if wrapped else [""])
    return lines[:4]  # cap at 4 lines


def make_quote_card(quote, author, output, size=(1080, 1080)) -> str:
    """Centered text-only card; shrinks font until the FULL quote fits."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    W, H = size
    img = Image.new("RGB", size)
    g = ImageDraw.Draw(img)
    for i in range(H):  # smooth diagonal-ish gradient: indigo -> deep navy
        t = i / H
        g.line([(0, i), (W, i)], fill=(int(58 - 30 * t), int(42 - 16 * t), int(110 - 50 * t)))
    d = ImageDraw.Draw(img)
    margin = 90
    text = f"\u201c{quote.strip()}\u201d"
    for fs in range(80, 26, -2):
        font = _load_font(fs)
        # wrap by pixel width
        words, lines, cur = text.split(), [], ""
        for w_ in words:
            trial = (cur + " " + w_).strip()
            if d.textlength(trial, font=font) <= W - 2 * margin:
                cur = trial
            else:
                lines.append(cur); cur = w_
        if cur: lines.append(cur)
        line_h = int(fs * 1.25)
        block_h = len(lines) * line_h + (fs if author else 0) + 40
        if block_h <= H - 2 * margin:
            break
    y = (H - block_h) // 2
    for ln in lines:
        x = (W - d.textlength(ln, font=font)) // 2
        d.text((x, y), ln, font=font, fill=(255, 255, 255))
        y += line_h
    if author:
        af = _load_font(max(26, int(fs * 0.6)))
        a = f"\u2014 {author.lstrip('\u2014- ').strip()}"
        y += 30
        d.line([(W // 2 - 60, y - 12), (W // 2 + 60, y - 12)], fill=(255, 196, 80), width=4)
        d.text(((W - d.textlength(a, font=af)) // 2, y + 6), a, font=af, fill=(255, 210, 120))
    img.save(output)
    return str(output)


def make_title_card(image_path, title, output, size=(1080, 1080), subtitle="") -> str:
    if not (image_path and os.path.exists(image_path)):
        return make_quote_card(title, subtitle, output, size)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)

    if image_path and os.path.exists(image_path):
        img = Image.open(image_path).convert("RGB")
        w, h = img.size
        side = min(w, h)
        img = img.crop(((w - side) // 2, (h - side) // 2,
                        (w + side) // 2, (h + side) // 2)).resize(size)
    else:
        # tasteful dark gradient background for text-only (quotes) cards
        img = Image.new("RGB", size, (24, 28, 46))
        g = ImageDraw.Draw(img)
        for i in range(size[1]):
            t = i / size[1]
            g.line([(0, i), (size[0], i)],
                   fill=(int(24 + 26 * (1 - t)), int(28 + 30 * (1 - t)), int(46 + 40 * (1 - t))))

    img = img.convert("RGBA")

    # bottom gradient for text legibility
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    grad_h = size[1] // 2
    for i in range(grad_h):
        od.line([(0, size[1] - i), (size[0], size[1] - i)],
                fill=(0, 0, 0, int(210 * (1 - i / grad_h))))
    img = Image.alpha_composite(img, overlay)

    d = ImageDraw.Draw(img)
    lines = _wrap(title)
    font_size = 72
    while font_size > 28:
        font = _load_font(font_size)
        maxw = max((d.textlength(ln, font=font) for ln in lines), default=0)
        if maxw <= size[0] - 100 and len(lines) * (font_size + 6) <= grad_h - 120:
            break
        font_size -= 4
    font = _load_font(font_size)

    # subtitle (e.g. author) sits at the very bottom; title is stacked above it
    sub_font = _load_font(max(28, font_size // 2))
    sub_y = size[1] - 60
    if subtitle:
        d.text((50, sub_y), subtitle, font=sub_font, fill=(225, 225, 225, 255))

    title_block_h = len(lines) * (font_size + 6)
    y = sub_y - 14 - title_block_h
    for ln in lines:
        d.text((50, y), ln, font=font, fill=(255, 255, 255, 255))
        y += font_size + 6

    img.convert("RGB").save(output)
    return str(output)


def make_video(image_path, title, output, duration=8, size=(1080, 1080), subtitle="") -> str:
    card = make_title_card(image_path, title, "downloads/card.png", size, subtitle)
    output = str(Path(output))
    Path(output).parent.mkdir(parents=True, exist_ok=True)

    fps = 24
    frames = int(duration * fps)
    zoom_end = 1.12
    rate = (zoom_end - 1.0) / frames

    vf = (
        f"scale={size[0]}:{size[1]},"
        f"zoompan=z='min(zoom+{rate:.6f},{zoom_end})':d={frames}:"
        f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"s={size[0]}x{size[1]}:fps={fps}"
    )
    cmd = [FFMPEG, "-y", "-loop", "1", "-i", card,
           "-t", str(duration), "-vf", vf,
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(fps), output]
    subprocess.run(cmd, check=True, capture_output=True)
    return output
