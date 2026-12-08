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


def _layout(words, max_w, max_h, max_fs=104):
    """Pick the largest font where all words fit; return (font, size, lines-of-word-indexes)."""
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    for fs in range(max_fs, 40, -4):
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


def _word_weights(words):
    """How long each word takes to say (longer words + pauses after punctuation)."""
    return [len(w.strip(".,;:!?\"'")) + 2 + (5 if w.rstrip("\"'")[-1:] in ".!?" else
                                               2.5 if w.rstrip("\"'")[-1:] in ",;:" else 0)
            for w in words]


def _chunks(text, max_words=17):
    """Split the explanation into screen-sized pieces (whole sentences where possible)."""
    import re
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", text.replace("\n", " ").strip()):
        w = sent.split()
        while len(w) > max_words:   # long sentence: cut after a comma near the middle, else in half
            cut = next((i + 1 for i in range(len(w) // 2 - 3, len(w) // 2 + 4)
                        if 0 < i < len(w) - 3 and w[i][-1:] in ",;:"), len(w) // 2)
            out.append(w[:cut])
            w = w[cut:]
        if w:
            out.append(w)
    return out


def _faded(img, alpha):
    if alpha >= 255:
        return img
    r, g, b, a = img.split()
    a = a.point(lambda v: v * alpha // 255)
    return Image.merge("RGBA", (r, g, b, a))


def _photo_mouth(src, level, acfg):
    """Real-photo lip-sync: gently drops the lower lip + chin and shows a dark mouth
    opening between the lips. level 0 = untouched photo, 1-3 = more and more open."""
    import numpy as np
    if not level:
        return src
    a = np.asarray(src.convert("RGB")).astype(np.float32)
    H, W = a.shape[:2]
    mx, my = acfg.get("mouth_center", [342, 412])
    half = float(acfg.get("mouth_width", 92)) / 2
    curve = float(acfg.get("mouth_curve", 4))        # lip line is this many px lower at the corners
    chin = float(acfg.get("chin_y", 485))
    A = float(acfg.get("open_px", [0, 7, 12, 17])[level])
    ys, xs = np.mgrid[0:H, 0:W].astype(np.float32)
    u = np.clip((xs - mx) / (half * 1.25), -1, 1)
    bump = np.cos(u * np.pi / 2) ** 2                # 1 in the middle, 0 at the corners
    line = my + curve * u ** 2                       # where the lips meet
    jaw = np.clip((xs - mx) / (half * 1.9), -1, 1)
    jawb = np.cos(jaw * np.pi / 2) ** 2
    below = ys >= line
    f = np.clip(1 - (ys - line) / (chin - line), 0, 1)
    d = A * np.where(below, np.maximum(bump, jawb * 0.85) * f, 0)
    ysrc = ys - d
    # bilinear sample
    y0 = np.clip(np.floor(ysrc).astype(int), 0, H - 2)
    t = (ysrc - y0)[..., None]
    xi = xs.astype(int)
    out = a[y0, xi] * (1 - t) + a[y0 + 1, xi] * t
    # mouth interior where the lower lip moved away
    gap = below & (ysrc < line)
    depth = np.clip((line - ysrc) / max(A, 1), 0, 1)[..., None]   # 0 at upper lip .. 1 at lower lip
    inner = np.array([45, 10, 16], np.float32) * (1 - depth) + np.array([105, 32, 40], np.float32) * depth
    if level >= 2:   # hint of upper teeth just under the top lip
        teeth = (depth < 0.22)[..., 0] & (np.abs(xs - mx) < half * 0.45)
        inner[teeth] = inner[teeth] * 0.45 + np.array([205, 195, 190], np.float32) * 0.55
    m = (gap * np.clip(bump * 1.6, 0, 1))[..., None]
    out = out * (1 - m) + inner * m
    from PIL import Image as _I, ImageFilter as _F
    res = _I.fromarray(np.clip(out, 0, 255).astype(np.uint8))
    # soften the edges of the opening slightly
    soft = res.filter(_F.GaussianBlur(0.8))
    mask = _I.fromarray((np.clip(m[..., 0] * 3, 0, 1) * 255).astype(np.uint8)).filter(_F.MaxFilter(3))
    res.paste(soft, (0, 0), mask)
    return res.convert("RGBA")


def _avatar_states(acfg):
    """Talking-avatar badge: the Page's cartoon girl in a circle, with 4 mouth shapes
    (0 = her normal smile, 1-3 = mouth more and more open). Returns 4 RGBA images."""
    base = Path(__file__).resolve().parent
    src = Image.open(base / acfg.get("image", "page_profile.jpg")).convert("RGBA")
    S = 4  # draw at 4x for smooth edges
    big = src.resize((src.width * S, src.height * S), Image.LANCZOS)
    mx, my = acfg.get("mouth_center", [206, 289])
    mw = int(acfg.get("mouth_width", 46))
    skin = tuple(acfg.get("skin_color", [255, 230, 217])) + (255,)
    line = (60, 30, 20, 255)
    states = []
    photo = acfg.get("style", "cartoon") == "photo"
    for level in range(4):
        if photo:
            im = _photo_mouth(src, level, acfg).resize(big.size, Image.LANCZOS)
        else:
            im = big.copy()
        if level and not photo:
            d = ImageDraw.Draw(im)
            # hide the drawn smile
            d.ellipse(((mx - mw / 2 - 3) * S, (my - 10) * S, (mx + mw / 2 + 3) * S, (my + 10) * S), fill=skin)
            w = mw * (0.6 + 0.12 * level)           # mouth width
            h = 5 + 8 * level                        # mouth opening
            top = my - 4
            box = ((mx - w / 2) * S, (top - h) * S, (mx + w / 2) * S, (top + h) * S)
            d.chord(box, 0, 180, fill=(150, 45, 55, 255), outline=line, width=int(1.8 * S))
            if level >= 2:  # little tongue
                tw = w * 0.5
                d.chord(((mx - tw / 2) * S, (top + h * 0.45) * S, (mx + tw / 2) * S, (top + h * 1.45) * S),
                        180, 360, fill=(235, 120, 130, 255))
        # crop to the face and make it round
        zoom = float(acfg.get("zoom", 0.85))
        side = int(min(src.size) * zoom * S)
        cx = int(big.width * float(acfg.get("center_x", 0.5)))
        cy = int(big.height * float(acfg.get("center_y", 0.55)))
        crop = im.crop((cx - side // 2, cy - side // 2, cx + side // 2, cy + side // 2))
        size = int(acfg.get("size", 260))
        ring = max(6, size // 28)
        canvas = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
        face = crop.resize((size * S - 2 * ring * S, size * S - 2 * ring * S), Image.LANCZOS)
        mask = Image.new("L", face.size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, face.width - 1, face.height - 1), fill=255)
        cd = ImageDraw.Draw(canvas)
        cd.ellipse((0, 0, size * S - 1, size * S - 1), fill=(255, 255, 255, 255))            # white ring
        canvas.paste(face, (ring * S, ring * S), mask)
        states.append(canvas.resize((size, size), Image.LANCZOS))
    return states


def _mouth_levels(track, sr, fps=30):
    """Voice loudness per video frame -> mouth level 0..3 (simple lip-sync)."""
    import numpy as np
    hop = sr // fps
    n = len(track) // hop
    rms = np.array([float(np.sqrt(np.mean(track[i * hop:(i + 1) * hop] ** 2))) for i in range(n)])
    if not len(rms) or rms.max() <= 0:
        return [0] * n
    rms = rms / np.percentile(rms[rms > 0], 95)
    levels = np.digitize(rms, [0.12, 0.35, 0.65])
    # tiny smoothing: no single-frame flicker
    out = list(levels)
    for i in range(1, len(out) - 1):
        if out[i - 1] == out[i + 1] != out[i]:
            out[i] = out[i - 1]
    return [int(x) for x in out]


KOKORO_FILES = {
    "kokoro-v1.0.int8.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}


def _speak(texts, vcfg):
    """Read each text aloud with the free Kokoro voice (Apache-2.0). Returns ([float32 arrays], sample_rate)."""
    import requests
    from kokoro_onnx import Kokoro
    cache = Path(os.path.expanduser(vcfg.get("model_dir", "~/.cache/kokoro")))
    cache.mkdir(parents=True, exist_ok=True)
    for name, url in KOKORO_FILES.items():
        f = cache / name
        if not f.exists() or f.stat().st_size < 1_000_000:
            print(f"   [voice] downloading {name} (first run only)…")
            with requests.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(f, "wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
    k = Kokoro(str(cache / "kokoro-v1.0.int8.onnx"), str(cache / "voices-v1.0.bin"))
    voice = vcfg.get("voice", "af_heart")
    lang = vcfg.get("lang") or ("en-gb" if voice.startswith("b") else "en-us")
    out, sr = [], 24000
    for t in texts:
        if not t:
            out.append(None)
            continue
        samples, sr = k.create(t, voice=voice, speed=float(vcfg.get("speed", 0.9)), lang=lang)
        out.append(samples.astype("float32"))
    return out, sr


def make_reel(quote, author, background, output, cfg=None, talk=None):
    """talk = {"explain": "...", "question": "..."} -> after the quote she explains it in
    simple words and asks the viewers a personal question (about 60 seconds in total)."""
    cfg = cfg or {}
    per_word = float(cfg.get("seconds_per_word", 0.38))
    hold = float(cfg.get("hold_seconds", 3.0))
    lead_in = float(cfg.get("lead_in_seconds", 0.6))
    max_dur = float(cfg.get("max_seconds", 30))
    music_dir = cfg.get("music_dir", "music")

    words = [w for w in quote.replace("\n", " ").split(" ") if w]
    acfg = cfg.get("avatar", {}) or {}
    avatar_on = bool(acfg.get("enabled", False)) and bool((cfg.get("voice", {}) or {}).get("enabled", False))
    if avatar_on:  # quote sits higher; the talking girl goes below it
        area_top, area_bottom = 300, int(acfg.get("top_y", 1250)) - 40
        afs_guess = 60
        font, fs, lines = _layout(words, W - 180, area_bottom - area_top - afs_guess - 70)
        block_h = len(lines) * int(fs * 1.3)
        top_y = area_top + max(0, (area_bottom - area_top - block_h - afs_guess - 50) // 2)
    else:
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

    # ---- optional voice-over: words appear in step with the voice ----
    vcfg = cfg.get("voice", {}) or {}
    voice_audio = None  # (quote_samples, author_samples, sr)
    if vcfg.get("enabled", False):
        try:
            spoken_author = author.strip() if author and author.strip().lower() not in ("unknown", "anonymous") else ""
            texts = [quote.replace("\n", " "), spoken_author]
            if talk:
                texts += [talk.get("explain", ""), talk.get("question", "")]
                texts += [cfg.get("question_hint_spoken", "") or ""]   # e.g. "Comment below."
            snds, sr = _speak(texts, vcfg)
            q_snd, a_snd = snds[0], snds[1]
            talk_snd = snds[2:] if talk else []
            voice_audio = (q_snd, a_snd, sr)
            print(f"   [voice] {vcfg.get('voice', 'af_heart')}: {len(q_snd) / sr:.1f}s")
        except Exception as e:
            print(f"   [voice] failed, making a silent Reel instead: {e}")
            voice_audio = None

    if voice_audio:
        q_dur = len(voice_audio[0]) / voice_audio[2]
        # longer words take longer to say; the voice also pauses after . , ; etc.
        weights = _word_weights(words)
        slots = [q_dur * w_ / sum(weights) for w_ in weights]
    else:
        slots = [per_word] * len(words)

    blank = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    add(blank, lead_in)
    fade_steps = (90, 170, 255)
    for k in range(len(words)):
        fade_dt = min(0.05, slots[k] / 4)
        for a in fade_steps:
            add(_render_stage(words, pos, font, fs, k, a, "", 0, author_xy, afont), fade_dt)
        add(_render_stage(words, pos, font, fs, k, 255, "", 0, author_xy, afont),
            max(0.02, slots[k] - fade_dt * len(fade_steps)))
    author_gap = float(vcfg.get("author_gap", 0.35)) if voice_audio else 0.0
    if author_gap:
        add(_render_stage(words, pos, font, fs, len(words), 0, "", 0, author_xy, afont), author_gap)
    author_start = sum(d for _, d in frames)
    for a in (80, 160, 255):  # all words white, author fades in
        add(_render_stage(words, pos, font, fs, len(words), 0, author_txt, a, author_xy, afont), 0.08)
    talk_starts = []   # (seconds, samples) for the explanation + question voice
    full_quote = _render_stage(words, pos, font, fs, len(words), 0, author_txt, 255, author_xy, afont)
    if voice_audio and talk and talk_snd and talk_snd[0] is not None:
        sr = voice_audio[2]
        a_len = len(voice_audio[1]) / sr if voice_audio[1] is not None else 0
        add(full_quote, max(1.4, a_len + 0.9))           # let the quote sink in
        if avatar_on:
            t_top, t_bot = 300, int(acfg.get("top_y", 1250)) - 40
        else:
            t_top, t_bot = 330, H - 420
        for a in (190, 110, 40):                          # quote fades out
            add(_faded(full_quote, a), 0.07)
        gap = float(cfg.get("talk_gap_seconds", 0.45))
        add(blank, gap)

        def word_stages(ws, seg_slots, max_fs, top_pad=0, label=None, bot_pad=0):
            room = t_bot - t_top - top_pad - bot_pad
            f_, fs_, lines_ = _layout(ws, W - 180, room, max_fs=max_fs)
            bh = len(lines_) * int(fs_ * 1.3)
            ty = t_top + top_pad + max(0, (room - bh) // 2)
            pos_, _ = _positions(ws, f_, fs_, lines_, ty)

            def stage(k, alpha):
                im = _render_stage(ws, pos_, f_, fs_, k, alpha, "", 0, (0, 0), afont)
                if label:
                    d = ImageDraw.Draw(im)
                    lf = _font(48)
                    lw = d.textlength(label, font=lf)
                    d.text(((W - lw) / 2, ty - 110), label, font=lf, fill=(255, 214, 102, 255),
                           stroke_width=3, stroke_fill=(0, 0, 0, 200))
                return im
            for k in range(len(ws)):
                fdt = min(0.05, seg_slots[k] / 4)
                for a in (110, 200):
                    add(stage(k, a), fdt)
                add(stage(k, 255), max(0.02, seg_slots[k] - 2 * fdt))
            return stage(len(ws), 0)

        # 1) explanation, a sentence at a time
        e_snd = talk_snd[0]
        e_dur = len(e_snd) / sr
        pieces = _chunks(talk["explain"])
        allw = [w for c in pieces for w in c]
        ew = _word_weights(allw)
        slots_e = [e_dur * x / sum(ew) for x in ew]
        talk_starts.append((sum(d for _, d in frames), e_snd))
        i = 0
        for c in pieces:
            last = word_stages(c, slots_e[i:i + len(c)], int(cfg.get("talk_font_max", 78)))
            i += len(c)
            add(last, 0.12)
            for a in (150, 60):
                add(_faded(last, a), 0.05)
        add(blank, gap + 0.25)

        # 2) the personal question for the comments
        if len(talk_snd) > 1 and talk_snd[1] is not None:
            q2 = talk["question"].split()
            q_dur = len(talk_snd[1]) / sr
            qw = _word_weights(q2)
            talk_starts.append((sum(d for _, d in frames), talk_snd[1]))
            last = word_stages(q2, [q_dur * x / sum(qw) for x in qw],
                               int(cfg.get("talk_font_max", 78)) + 6, top_pad=120,
                               label=cfg.get("question_label", "YOUR TURN"), bot_pad=90)
            end_img = last.copy()
            d = ImageDraw.Draw(end_img)
            hint = cfg.get("question_hint", "Tell me in the comments \u2193")
            hf = _font(46)
            hw = d.textlength(hint, font=hf)
            d.text(((W - hw) / 2, t_bot - 40), hint, font=hf, fill=(255, 255, 255, 235),
                   stroke_width=3, stroke_fill=(0, 0, 0, 200))
            hint_snd = talk_snd[2] if len(talk_snd) > 2 and talk_snd[2] is not None and len(talk_snd[2]) else None
            if hint_snd is not None:
                add(last, 0.25)                                 # tiny pause after the question
                talk_starts.append((sum(d for _, d in frames), hint_snd))   # she says it as it appears
            for a in (90, 170, 255):
                add(Image.alpha_composite(last, _faded(end_img, a)), 0.08)
            so_far = sum(d for _, d in frames)
            hold_end = float(cfg.get("talk_end_hold", 2.8))
            if hint_snd is not None:
                hold_end = max(hold_end, len(hint_snd) / sr + 1.6)
            add(end_img, max(hold_end, float(cfg.get("min_seconds", 12)) - so_far))
        else:
            add(full_quote, 2.0)
    else:
        end_hold = hold
        if voice_audio and voice_audio[1] is not None:
            end_hold = max(hold, len(voice_audio[1]) / voice_audio[2] + 1.5)
        # never shorter than min_seconds (Facebook only pays for Reels of 10s+)
        so_far = sum(d for _, d in frames)
        end_hold = max(end_hold, float(cfg.get("min_seconds", 12)) - so_far)
        add(full_quote, end_hold)

    duration = min(max_dur, sum(d for _, d in frames))

    voice_wav = None
    if voice_audio:
        import numpy as np
        import soundfile as sf
        q_snd, a_snd, sr = voice_audio
        track = np.zeros(int(sr * (duration + 0.5)), dtype="float32")
        i0 = int(sr * lead_in)
        track[i0:i0 + len(q_snd)] = q_snd[:max(0, len(track) - i0)]
        if a_snd is not None:
            i1 = int(sr * (author_start + 0.1))
            track[i1:i1 + len(a_snd)] = a_snd[:max(0, len(track) - i1)]
        for t0, snd in talk_starts:
            i2 = int(sr * (t0 + 0.05))
            track[i2:i2 + len(snd)] = snd[:max(0, len(track) - i2)]
        peak = float(np.abs(track).max() or 1.0)
        track = track / peak * 0.9
        voice_wav = tmp / "voice.wav"
        sf.write(voice_wav, np.stack([track, track], axis=1), sr)

    avatar_list = None
    avatar_seq = None
    if avatar_on and voice_wav and acfg.get("style", "cartoon") in ("photo", "photos"):
        try:   # real photo: one frame per video frame (lips, blinks, head motion)
            import talking_head
            # what she says, and when (her face reacts to the meaning of the words)
            script = [dict(kind="quote", t0=lead_in, dur=len(q_snd) / sr, text=quote.replace("\n", " "))]
            if a_snd is not None:
                script.append(dict(kind="author", t0=author_start + 0.1, dur=len(a_snd) / sr, text=author or ""))
            talk_texts = [("explain", (talk or {}).get("explain", "")), ("question", (talk or {}).get("question", "")),
                          ("hint", cfg.get("question_hint_spoken", "") or "")]
            for (t0_, snd_), (kind_, txt_) in zip(talk_starts, talk_texts):
                script.append(dict(kind=kind_, t0=t0_ + 0.05, dur=len(snd_) / sr, text=txt_))
            avatar_seq = talking_head.render_frames(track, sr, acfg, tmp / "avatar",
                                                    n_frames=int(duration * 30) + 2, fps=30, script=script)
        except Exception as e:
            print(f"   [avatar] skipped: {e}")
            avatar_seq = None
    elif avatar_on and voice_wav:
        try:
            states = _avatar_states(acfg)
            for i, st in enumerate(states):
                st.save(tmp / f"mouth{i}.png")
            levels = _mouth_levels(track, sr, 30)
            runs = []  # merge equal neighbours -> (level, seconds)
            for lv in levels:
                if runs and runs[-1][0] == lv:
                    runs[-1][1] += 1
                else:
                    runs.append([lv, 1])
            avatar_list = tmp / "avatar.txt"
            with open(avatar_list, "w") as f:
                for lv, nfr in runs:
                    f.write(f"file '{tmp / f'mouth{lv}.png'}'\nduration {nfr / 30:.4f}\n")
                f.write(f"file '{tmp / 'mouth0.png'}'\n")
        except Exception as e:
            print(f"   [avatar] skipped: {e}")
            avatar_list = None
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
    if voice_wav:
        cmd += ["-i", str(voice_wav)]
    if avatar_list:
        cmd += ["-f", "concat", "-safe", "0", "-i", str(avatar_list)]
    elif avatar_seq:
        cmd += ["-framerate", "30", "-i", avatar_seq]

    music_vol = float(vcfg.get("music_volume_under_voice", 0.15)) if voice_wav else 0.8
    if avatar_list or avatar_seq:
        av_idx = 4 if voice_wav else 3
        asz = int(acfg.get("size", 260))
        ax = (W - asz) // 2
        ay = int(acfg.get("top_y", 1250))
        vid = (f"[bg][ov]overlay=0:0:eof_action=repeat[t];[{av_idx}:v]format=rgba,fps=30[avt];"
               f"[t][avt]overlay={ax}:{ay}:eof_action=repeat,format=yuv420p[v];")
    else:
        vid = "[bg][ov]overlay=0:0:eof_action=repeat,format=yuv420p[v];"
    fc = (f"{bg_chain};[1:v]format=rgba[ov];" + vid +
          f"[2:a]aresample=44100,afade=t=in:d=0.5,afade=t=out:st={max(0, duration - 1):.2f}:d=1,volume={music_vol}[m]")
    if voice_wav:
        fc += (";[3:a]aresample=44100[vo];"
               "[m][vo]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    else:
        fc += ";[m]anull[a]"
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]",
            "-t", f"{duration:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-profile:v", "high", "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
            "-movflags", "+faststart", str(output)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    shutil.rmtree(tmp, ignore_errors=True)
    if res.returncode != 0:
        raise RuntimeError("ffmpeg failed:\n" + res.stderr[-1500:])
    return str(output), duration
