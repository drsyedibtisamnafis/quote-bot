"""
reel_maker.py — vertical Reel (1080x1920) with word-by-word text reveal
over a nature background video.

How it works (100% free):
  1. Pillow pre-renders transparent PNG "stages": stage k shows the first k words
     (the newest word fades in over a few frames; it is highlighted in gold, then turns white).
  2. ffmpeg (bundled via imageio-ffmpeg) loops/crops the background video to 9:16,
     darkens it slightly for legibility, overlays the stage sequence, adds audio
     (your music from music/ if present, otherwise a silent track), and encodes H.264/AAC.
"""
import os
import random
import shutil
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
W, H = 1080, 1920

FONT_CANDIDATES = [
    str(Path(__file__).resolve().parent / "DejaVuSans-Bold.ttf"),  # bundled (works on any server)
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]


def _font(size):
    for c in FONT_CANDIDATES:
        if os.path.exists(c):
            return ImageFont.truetype(c, size)
    return ImageFont.load_default()


def _layout(words, max_w, max_h):
    """Pick the largest font where all words fit; return (font, size, lines-of-word-indexes)."""
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    for fs in range(104, 40, -4):
        f = _font(fs)
        space = probe.textlength(" ", font=f)
        lines, cur, cur_w = [], [], 0
        for i, w in enumerate(words):
            ww = probe.textlength(w, font=f)
            add = ww if not cur else cur_w + space + ww
            if cur and add > max_w:
                lines.append(cur)
                cur, cur_w = [i], ww
            else:
                cur.append(i)
                cur_w = add
        if cur:
            lines.append(cur)
        if len(lines) * int(fs * 1.3) <= max_h:
            return f, fs, lines
    return f, fs, lines


def _positions(words, font, fs, lines, top_y):
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    space = probe.textlength(" ", font=font)
    pos = {}
    y = top_y
    for ln in lines:
        widths = [probe.textlength(words[i], font=font) for i in ln]
        total = sum(widths) + space * (len(ln) - 1)
        x = (W - total) / 2
        for i, wdt in zip(ln, widths):
            pos[i] = (x, y)
            x += wdt + space
        y += int(fs * 1.3)
    return pos, y


def _render_stage(words, pos, font, fs, n_full, new_alpha, author, author_alpha, author_xy, afont):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    stroke = max(3, fs // 16)

    def draw(i, color, alpha):
        x, y = pos[i]
        d.text((x + 4, y + 5), words[i], font=font, fill=(0, 0, 0, int(140 * alpha / 255)))
        d.text((x, y), words[i], font=font, fill=color + (alpha,),
               stroke_width=stroke, stroke_fill=(0, 0, 0, int(200 * alpha / 255)))

    for i in range(n_full):
        draw(i, (255, 255, 255), 255)
    if new_alpha and n_full < len(words):
        draw(n_full, (255, 214, 102), new_alpha)  # newest word in gold
    if author and author_alpha:
        d.text(author_xy, author, font=afont, fill=(255, 214, 102, author_alpha),
               stroke_width=3, stroke_fill=(0, 0, 0, int(200 * author_alpha / 255)))
    return img


def _watermark_layer(cfg):
    """Full-frame RGBA layer with the brand badge: round logo + name in a soft pill."""
    wm = (cfg or {}).get("watermark", {}) or {}
    if not wm.get("enabled", False):
        return None
    base = Path(__file__).resolve().parent
    text = wm.get("text", "").strip()
    logo_path = base / wm.get("image", "")
    opacity = float(wm.get("opacity", 0.92))
    size = int(wm.get("logo_size", 112))
    font = _font(int(wm.get("font_size", 46)))
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    tw = probe.textlength(text, font=font) if text else 0

    # Use the Page's CURRENT profile picture (so a new profile photo updates the logo too);
    # fall back to the bundled image if Facebook can't be reached.
    page_id = os.getenv("FB_PAGE_ID", "").strip()
    if wm.get("use_page_picture", True) and page_id:
        try:
            import requests
            r = requests.get(f"https://graph.facebook.com/{page_id}/picture",
                             params={"width": 400, "height": 400}, timeout=15)
            if r.ok and r.headers.get("content-type", "").startswith("image"):
                live = base / "downloads" / "page_logo.jpg"
                live.parent.mkdir(parents=True, exist_ok=True)
                live.write_bytes(r.content)
                logo_path = live
        except Exception as e:
            print(f"   [watermark] using bundled logo ({e})")

    logo = None
    if logo_path.exists() and logo_path.is_file():
        src = Image.open(logo_path).convert("RGBA")
        side = int(min(src.size) * float(wm.get("logo_zoom", 1.0)))
        src = src.crop(((src.width - side) // 2, (src.height - side) // 2,
                        (src.width + side) // 2, (src.height + side) // 2))
        big = size * 4  # supersample for smooth round edges
        src = src.resize((big, big), Image.LANCZOS)
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, big - 1, big - 1), fill=255)
        circ = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        circ.paste(src, (0, 0), mask)
        ring = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        ImageDraw.Draw(ring).ellipse((0, 0, big - 1, big - 1), outline=(255, 255, 255, 255), width=big // 18)
        circ.alpha_composite(ring)
        logo = circ.resize((size, size), Image.LANCZOS)

    pad, gap = 12, 18
    pill_h = (size if logo else int(font.size * 1.6)) + pad * 2
    pill_w = pad + (size if logo else 0) + (gap if logo and text else 0) + int(tw) + (pad * 2 if text else pad)
    margin_x, top_y = int(wm.get("margin_x", 36)), int(wm.get("top_y", 150))
    pos = wm.get("position", "top_right")
    x = W - margin_x - pill_w if "right" in pos else margin_x
    y = top_y if "top" in pos else H - top_y - pill_h

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle((x, y, x + pill_w, y + pill_h), radius=pill_h // 2, fill=(0, 0, 0, 95))
    cx = x + pad
    if logo:
        layer.alpha_composite(logo, (cx, y + pad))
        cx += size + gap
    if text:
        bbox = d.textbbox((0, 0), text, font=font)
        ty = y + (pill_h - (bbox[3] - bbox[1])) // 2 - bbox[1]
        d.text((cx, ty), text, font=font, fill=(255, 255, 255, 255),
               stroke_width=2, stroke_fill=(0, 0, 0, 160))
    if opacity < 1:
        alpha = layer.getchannel("A").point(lambda v: int(v * opacity))
        layer.putalpha(alpha)
    return layer


def make_reel(quote, author, background, output, cfg=None):
    cfg = cfg or {}
    per_word = float(cfg.get("seconds_per_word", 0.38))
    hold = float(cfg.get("hold_seconds", 3.0))
    lead_in = float(cfg.get("lead_in_seconds", 0.6))
    max_dur = float(cfg.get("max_seconds", 30))
    music_dir = cfg.get("music_dir", "music")

    words = [w for w in quote.replace("\n", " ").split(" ") if w]
    font, fs, lines = _layout(words, W - 180, int(H * 0.55))
    block_h = len(lines) * int(fs * 1.3)
    top_y = (H - block_h) // 2 - 60
    pos, bottom = _positions(words, font, fs, lines, top_y)

    afont = _font(max(44, int(fs * 0.55)))
    author_txt = f"— {author.strip()}" if author else ""
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    author_xy = ((W - probe.textlength(author_txt, font=afont)) / 2, bottom + 50)

    tmp = Path(tempfile.mkdtemp(prefix="reel_"))
    frames = []  # (png, duration)

    wm_layer = _watermark_layer(cfg)

    def add(img, dur):
        p = tmp / f"s{len(frames):04d}.png"
        if wm_layer is not None:
            img = img.copy()
            img.alpha_composite(wm_layer)
        img.save(p)
        frames.append((p, dur))

    blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    add(blank, lead_in)
    fade_steps, fade_dt = (90, 170, 255), 0.05
    for k in range(len(words)):
        for a in fade_steps:
            add(_render_stage(words, pos, font, fs, k, a, "", 0, author_xy, afont), fade_dt)
        add(_render_stage(words, pos, font, fs, k, 255, "", 0, author_xy, afont),
            max(0.05, per_word - fade_dt * len(fade_steps)))
    for a in (80, 160, 255):  # all words white, author fades in
        add(_render_stage(words, pos, font, fs, len(words), 0, author_txt, a, author_xy, afont), 0.08)
    add(_render_stage(words, pos, font, fs, len(words), 0, author_txt, 255, author_xy, afont), hold)

    duration = min(max_dur, sum(d for _, d in frames))
    lst = tmp / "list.txt"
    with open(lst, "w") as f:
        for p, dur in frames:
            f.write(f"file '{p}'\nduration {dur:.3f}\n")
        f.write(f"file '{frames[-1][0]}'\n")  # concat demuxer quirk: repeat last

    # audio: random track from music/ if present, else silence
    music = None
    if os.path.isdir(music_dir):
        tracks = [os.path.join(music_dir, m) for m in os.listdir(music_dir)
                  if m.lower().endswith((".mp3", ".m4a", ".wav", ".ogg", ".aac"))]
        music = random.choice(tracks) if tracks else None

    Path(output).parent.mkdir(parents=True, exist_ok=True)
    cmd = [FFMPEG, "-y"]
    if background and os.path.exists(background):
        cmd += ["-stream_loop", "-1", "-i", background]
        bg_chain = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                    f"crop={W}:{H},setsar=1,fps=30,eq=saturation=1.1,"
                    f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.35:t=fill[bg]")
    else:  # no background found -> animated gradient fallback
        cmd += ["-f", "lavfi", "-i", f"gradients=s={W}x{H}:c0=0x2a1f5c:c1=0x0d3b4f:speed=0.01:r=30"]
        bg_chain = "[0:v]setsar=1,fps=30[bg]"
    cmd += ["-f", "concat", "-safe", "0", "-i", str(lst)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", music]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

    fc = (f"{bg_chain};[1:v]format=rgba[ov];"
          f"[bg][ov]overlay=0:0:eof_action=repeat,format=yuv420p[v];"
          f"[2:a]afade=t=in:d=0.5,afade=t=out:st={max(0, duration - 1):.2f}:d=1,volume=0.8[a]")
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]",
            "-t", f"{duration:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-profile:v", "high", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart", str(output)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    shutil.rmtree(tmp, ignore_errors=True)
    if res.returncode != 0:
        raise RuntimeError("ffmpeg failed:\n" + res.stderr[-1500:])
    return str(output), duration
