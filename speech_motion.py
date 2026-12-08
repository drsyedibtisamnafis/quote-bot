"""
speech_motion.py — how a real person moves while speaking, driven by the voice (and the words).

Based on speech research (see Zoya_speech_research.md):
  * pitch accents (stressed words) are found from the VOICE PITCH, not loudness
  * eyebrows rise ~60 ms BEFORE a stressed word, the head nods just AFTER it
  * each speaker has 2-3 personal nod shapes that she repeats (her "style")
  * a small lead-in head movement and an in-breath before each phrase
  * speakers glance away when starting a thought and come back to the listener
    for the key words and the end (Kendon: >70 % of utterances)
  * eyes move first, the head follows ~70 ms later; the upper lid follows a downward look
  * blinks cluster at phrase ends, at the start of speaking and with glances (~25/min)
  * questions end with a head tilt (~4 deg) + raised brows, statements with a settling nod
  * expression follows meaning: warm (cheeks up, eyes narrow a little) on hopeful words,
    a soft concerned brow on hard words
  * the face is never perfectly symmetric: one side moves 30-80 ms later and ~10 % less

Pure numpy (free, runs on GitHub's computers). `plan()` returns one value per video frame.
"""
from __future__ import annotations

import math
import re

import numpy as np

HOP = 0.01   # analysis step: 10 ms

POSITIVE = set("""hope hopes hopeful dream dreams start starts begin begins beginning believe believes love loves
loved happy happiness joy success succeed grow grows growth strong strength brave courage light smile smiles
win wins gift beautiful peace kind kindness proud great best possible free freedom shine shines rise rises
better bright future faith grateful thankful laugh alive magic wonderful amazing yes together friend friends
heart calm gentle warm wisdom wise new chance opportunity achieve achieved""".split())
SERIOUS = set("""fear fears afraid hard harder fail fails failed failure failures pain alone lost struggle
struggles difficult doubt doubts sad never mistake mistakes hurt scared tired weak wrong worry worried broken
dark darkness quit stop stuck lonely cry tears problem problems storm storms anxious stress pressure regret
loss enemy hate impossible""".split())
NEGATIVE = set("""no not never don't dont can't cant won't wont isn't isnt doesn't doesnt didn't didnt nothing
nobody nowhere neither nor without stop""".split())
AFFIRM = set("""yes yeah agree right exactly true absolutely sure okay indeed""".split())
YOU = {"you", "your", "you're", "yourself", "you'll", "you've"}


# ------------------------------------------------------------------ voice analysis
def _frames(x, win, hop):
    n = 1 + max(0, (len(x) - win) // hop)
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    return x[idx]


def pitch_track(track, sr, fmin=110.0, fmax=420.0):
    """Fundamental frequency (Hz, 0 = unvoiced) every 10 ms, by normalised autocorrelation."""
    x = np.asarray(track, np.float32)
    hop = int(sr * HOP)
    win = int(sr * 0.04)
    pad = np.pad(x, (win // 2, win))
    F = _frames(pad, win, hop)
    F = F - F.mean(1, keepdims=True)
    rms = np.sqrt((F ** 2).mean(1))
    nfft = 1 << int(math.ceil(math.log2(2 * win)))
    spec = np.fft.rfft(F * np.hanning(win)[None, :], nfft)
    r = np.fft.irfft(np.abs(spec) ** 2, nfft)[:, :win]
    r0 = r[:, :1] + 1e-9
    r = r / r0
    lo, hi = int(sr / fmax), min(win - 2, int(sr / fmin))
    seg = r[:, lo:hi]
    k = seg.argmax(1)
    peak = seg[np.arange(len(k)), k]
    lag = (k + lo).astype(np.float64)
    # parabolic interpolation
    i = np.clip(k + lo, 1, win - 2)
    a, b, c = r[np.arange(len(i)), i - 1], r[np.arange(len(i)), i], r[np.arange(len(i)), i + 1]
    den = a - 2 * b + c
    with np.errstate(divide="ignore", invalid="ignore"):
        off = np.where(np.abs(den) > 1e-9, 0.5 * (a - c) / den, 0.0)
    lag = lag + np.clip(np.nan_to_num(off), -1, 1)
    f0 = sr / np.maximum(lag, 1)
    thr = 0.03 * (np.percentile(rms, 95) + 1e-9)
    voiced = (peak > 0.35) & (rms > thr) & np.isfinite(f0)
    f0 = np.where(voiced, f0, 0.0)
    # remove octave jumps against a running median, then a 5-point median filter
    v = f0 > 0
    if v.sum() > 10:
        med = np.median(f0[v])
        for j in np.where(v)[0]:
            while f0[j] > 1.6 * med:
                f0[j] /= 2
            while f0[j] < 0.62 * med:
                f0[j] *= 2
        g = f0.copy()
        for j in np.where(v)[0]:
            w = f0[max(0, j - 2):j + 3]
            w = w[w > 0]
            g[j] = np.median(w)
        f0 = g
    return f0, rms


def analyze(track, sr, script=None):
    """Phrases, syllable peaks, pitch accents, phrase-final rises/falls (all in seconds)."""
    f0, rms = pitch_track(track, sr)
    n = len(f0)
    t = np.arange(n) * HOP
    v = f0 > 0
    st = np.zeros(n)
    if v.any():
        st[v] = 12 * np.log2(f0[v] / np.median(f0[v]))
    ref = np.percentile(rms, 95) + 1e-9
    en = np.convolve(rms / ref, np.hanning(7) / np.hanning(7).sum(), "same")
    act = en > 0.06
    # phrases = speech separated by >= 0.18 s silence
    phrases, j = [], 0
    while j < n:
        if act[j]:
            k = j
            while k < n:
                if not act[k]:
                    gap_end = k
                    while gap_end < n and not act[gap_end]:
                        gap_end += 1
                    if gap_end - k >= 18 or gap_end >= n:
                        break
                    k = gap_end
                else:
                    k += 1
            if (k - j) * HOP > 0.12:
                phrases.append([t[j], t[min(k, n - 1)]])
            j = k
        else:
            j += 1
    # syllable nuclei = local energy peaks (>= 120 ms apart)
    nuc = []
    for i in range(2, n - 2):
        if en[i] > 0.12 and en[i] >= en[i - 1] and en[i] > en[i + 1] and en[i] == en[max(0, i - 6):i + 7].max():
            if not nuc or i - nuc[-1] >= 12:
                nuc.append(i)
            elif en[i] > en[nuc[-1]]:
                nuc[-1] = i
    # accent strength: pitch above the phrase's falling trend + loudness
    feats = []
    for i in nuc:
        lo, hi = max(0, i - 8), min(n, i + 9)
        vv = v[lo:hi]
        if not vv.any():
            continue
        ph = next((p for p in phrases if p[0] - 0.05 <= t[i] <= p[1] + 0.05), None)
        if ph is None:
            continue
        a, b = int(ph[0] / HOP), int(ph[1] / HOP) + 1
        pv = v[a:b]
        if pv.sum() > 5:
            coef = np.polyfit(t[a:b][pv], st[a:b][pv], 1)
            trend = np.polyval(coef, t[i])
        else:
            trend = 0.0
        local = st[lo:hi][vv].max()
        feats.append((i, local - trend, math.log(en[i] + 1e-3), ph))
    accents = []
    if feats:
        P = np.array([f[1] for f in feats])
        E = np.array([f[2] for f in feats])
        z = 0.65 * (P - P.mean()) / (P.std() + 1e-6) + 0.35 * (E - E.mean()) / (E.std() + 1e-6)
        order = np.argsort(-z)
        taken = []
        for oi in order:
            if z[oi] < 0.35:
                break
            ti = t[feats[oi][0]]
            if all(abs(ti - x) >= 0.38 for x in taken):
                taken.append(ti)
                ph = feats[oi][3]
                pos = (ti - ph[0]) / max(ph[1] - ph[0], 1e-3)
                accents.append(dict(t=ti, z=float(z[oi]), strong=bool(z[oi] > 1.1), pos=float(pos)))
        accents.sort(key=lambda d: d["t"])
    # phrase-final contour
    out_ph = []
    prev_end = -9.0
    for p0, p1 in phrases:
        a, b = int(max(p0, p1 - 0.35) / HOP), int(p1 / HOP) + 1
        vv = v[a:b]
        slope = 0.0
        if vv.sum() > 4:
            slope = float(np.polyfit(t[a:b][vv], st[a:b][vv], 1)[0]) * 0.35
        out_ph.append(dict(t0=p0, t1=p1, pause_before=p0 - prev_end, rise=slope > 1.5, slope=slope))
        prev_end = p1
    for i, p in enumerate(out_ph):
        p["pause_after"] = (out_ph[i + 1]["t0"] - p["t1"]) if i + 1 < len(out_ph) else 9.0
    return dict(phrases=out_ph, accents=accents, f0=f0, en=en, dur=len(track) / sr)


# ------------------------------------------------------------------ words -> times
def _word_weight(w):
    core = re.sub(r"[^A-Za-z']", "", w)
    x = 0.35 + 0.075 * len(core)
    if w.endswith((".", "!", "?")):
        x += 0.45
    elif w.endswith((",", ";", ":")):
        x += 0.25
    return x


def word_times(script):
    """script: [dict(kind, t0, dur, text)] -> [(t, word_lower, kind, is_last_of_segment)]"""
    out = []
    for seg in script or []:
        words = (seg.get("text") or "").split()
        if not words or seg.get("dur", 0) <= 0:
            continue
        ws = np.array([_word_weight(w) for w in words])
        edges = np.concatenate([[0], np.cumsum(ws)]) / ws.sum() * seg["dur"]
        for k, w in enumerate(words):
            out.append((seg["t0"] + (edges[k] + edges[k + 1]) / 2,
                        re.sub(r"[^a-z']", "", w.lower()), seg.get("kind", ""), k == len(words) - 1))
    return out


# ------------------------------------------------------------------ motion building blocks
def _bump(n, fps, t_peak, rise, hold, fall, amp, out):
    """Eased bump (fast onset, slower decay) added with max() into out."""
    a = int((t_peak - rise) * fps)
    for i in range(max(0, a), min(n, int((t_peak + hold + fall) * fps) + 1)):
        tt = i / fps
        if tt < t_peak:
            u = (tt - (t_peak - rise)) / rise
            val = 1 - (1 - max(0.0, min(1.0, u))) ** 2          # ease-out (fast start)
        elif tt < t_peak + hold:
            val = 1.0
        else:
            u = (tt - t_peak - hold) / fall
            val = 0.5 + 0.5 * math.cos(math.pi * min(1.0, u))   # slow settle
        out[i] = max(out[i], amp * val)


def _add_kernel(n, fps, t0, times, vals, amp, out):
    """Add a piecewise-smooth shape (times rel. to t0, values) into out."""
    times = np.asarray(times, np.float64)
    vals = np.asarray(vals, np.float64)
    a, b = int((t0 + times[0]) * fps), int((t0 + times[-1]) * fps) + 1
    for i in range(max(0, a), min(n, b)):
        tt = i / fps - t0
        k = int(np.clip(np.searchsorted(times, tt) - 1, 0, len(times) - 2))
        u = (tt - times[k]) / max(times[k + 1] - times[k], 1e-6)
        u = u * u * (3 - 2 * u)
        out[i] += amp * (vals[k] + (vals[k + 1] - vals[k]) * u)


NOD_SHAPES = {   # head pitch (+ = down), times in s relative to the accent
    "quick": ([-0.06, 0.06, 0.30], [0.0, 1.0, 0.0]),
    "overshoot": ([-0.06, 0.06, 0.28, 0.55], [0.0, 1.0, -0.35, 0.0]),
    "hold": ([-0.06, 0.07, 0.32, 1.05], [0.0, 1.0, 0.85, 0.0]),
}


def plan(an, n, fps, rng, script=None, mood=None):
    """Per-frame motion for n frames. rng = random.Random. Returns dict of numpy arrays."""
    mood = mood or {}
    z = lambda: np.zeros(n)
    brow_l, brow_r, concern, nod, roll, yaw_g = z(), z(), z(), z(), z(), z()
    gx, gy, blink, breath, cheek, squint, smile_add = z(), z(), z(), z(), z(), z(), z()
    lean = z()
    B = []                                       # blink events [time, closure]
    phrases, accents = an["phrases"], an["accents"]
    words = word_times(script)
    q_segs = [s for s in (script or []) if s.get("kind") == "question"]

    # ---- her personal style for this Reel (repeated patterns, like a real speaker)
    shapes = list(NOD_SHAPES)
    rng.shuffle(shapes)
    style_w = [0.62, 0.28, 0.10]
    dom = rng.choice([0, 1])                     # which eyebrow / mouth side leads
    lag = rng.choice([1, 2])                     # 33-66 ms later on the other side
    side_amp = rng.uniform(0.86, 0.93)
    look_side = rng.choice([-1.0, 1.0])          # where she looks when thinking
    tilt_side = rng.choice([-1.0, 1.0])
    brow_rate = mood.get("brow_rate", 0.6)
    liveliness = mood.get("motion", 1.0)

    # ---- eyebrows: ~60 ms before stressed words, more at the start of phrases
    braw = z()
    for ac in accents:
        p = (0.72 if ac["strong"] else 0.32) * (1.2 if ac["pos"] < 0.5 else 0.7) * (0.6 + 0.6 * brow_rate)
        if rng.random() < min(0.95, p):
            amp = rng.uniform(0.6, 1.0) if ac["strong"] else rng.uniform(0.3, 0.55)
            _bump(n, fps, ac["t"] - 0.06, 0.16, 0.10, 0.32, amp, braw)
    for ph in phrases:
        if ph["pause_before"] > 0.45 and rng.random() < 0.4:
            _bump(n, fps, ph["t0"] + 0.05, 0.18, 0.15, 0.35, rng.uniform(0.35, 0.6), braw)
    for tw, w, kind, last in words:
        if w in POSITIVE and rng.random() < 0.5:
            _bump(n, fps, tw - 0.06, 0.18, 0.2, 0.4, rng.uniform(0.35, 0.6), braw)
        if w in SERIOUS:
            _bump(n, fps, tw, 0.25, 0.45, 0.6, rng.uniform(0.55, 0.85), concern)
    # concern and a full brow raise don't happen together
    braw = braw * (1 - 0.8 * np.clip(concern, 0, 1))
    other = np.concatenate([np.zeros(lag), braw[:-lag]]) * side_amp
    brow_l, brow_r = (braw, other) if dom == 0 else (other, braw)

    # ---- head nods: just after stressed words, in her own 2-3 repeated shapes
    for ac in accents:
        p = (0.85 if ac["strong"] else 0.45) * (0.75 if ac["pos"] < 0.3 else 1.1)
        if rng.random() < min(0.95, p):
            name = rng.choices(shapes, weights=style_w)[0]
            ts, vs = NOD_SHAPES[name]
            amp = (0.020 if ac["strong"] else 0.012) * rng.uniform(0.8, 1.15) * liveliness
            _add_kernel(n, fps, ac["t"] + 0.07, ts, vs, amp, nod)
            _add_kernel(n, fps, ac["t"] + 0.07, ts, vs, amp * 22 * tilt_side * rng.uniform(0.2, 0.6), roll)

    # ---- every phrase: breath in, lead-in head move, gaze away/back, reset of head direction
    yaw_keys = [(0.0, 0.0)]
    last_t = an["dur"]
    for k, ph in enumerate(phrases):
        t0, t1 = ph["t0"], ph["t1"]
        if ph["pause_before"] > 0.5:
            # in-breath (at sentence pauses, ~12-18 breaths a minute like a real speaker): shoulders rise just before speaking, then slowly sink while talking
            amt = min(1.0, 0.45 + ph["pause_before"] / 1.2) * rng.uniform(0.85, 1.1)
            _add_kernel(n, fps, t0, [-0.48, -0.06, max(0.4, (t1 - t0) * 0.9)], [0, 1, 0], 0.0075 * amt, breath)
            # lead-in: slight down, then up as speech begins
            _add_kernel(n, fps, t0, [-0.32, -0.12, 0.14, 0.6], [0, 0.35, -0.5, 0], 0.010 * liveliness, nod)
        # head direction re-sets at phrase starts (slow movement spanning several words)
        if ph["pause_before"] > 0.2 or (yaw_keys and t0 - yaw_keys[-1][0] > 2.2):
            prev = yaw_keys[-1][1]
            val = -math.copysign(1, prev or rng.choice([-1, 1])) * rng.uniform(0.025, 0.08)
            if rng.random() < 0.25:
                val = rng.uniform(-0.02, 0.02)
            yaw_keys.append((max(t0 - 0.15, yaw_keys[-1][0] + 0.4), val))
        # gaze: look away at the start of a new thought, back to the camera before the key word
        new_thought = ph["pause_before"] > 0.35
        in_q = any(s["t0"] - 0.2 <= t0 <= s["t0"] + s["dur"] for s in q_segs)
        if new_thought and not in_q and (t1 - t0) > 0.8 and rng.random() < 0.62:
            dur = min(rng.uniform(0.45, 1.0), 0.5 * (t1 - t0))
            ga = look_side if rng.random() < 0.75 else -look_side
            down = rng.choice([0.0, 0.035, 0.05, -0.02])
            start = t0 - rng.uniform(0.05, 0.25)
            _add_kernel(n, fps, start, [0, 0.07, dur, dur + 0.12], [0, 1, 1, 0], ga * rng.uniform(0.07, 0.11), gx)
            _add_kernel(n, fps, start, [0, 0.07, dur, dur + 0.12], [0, 1, 1, 0], down, gy)
            # head follows the eyes ~70 ms later, only partly
            _add_kernel(n, fps, start + 0.07, [0, 0.2, dur, dur + 0.3], [0, 1, 1, 0], ga * rng.uniform(0.018, 0.03), yaw_g)
            # blink together with the gaze shift
            if rng.random() < 0.45:
                B.append([start + 0.03, rng.uniform(0.9, 1.0)])
        # phrase ending
        is_last_q = any(abs(t1 - (s["t0"] + s["dur"])) < 0.5 for s in q_segs)
        rising = ph["rise"] and ph["slope"] > 3.0 and not script     # no text known: trust the pitch
        if is_last_q or rising:
            # question / rising end: head lifts + tilts (~4 deg), brows up, kept while she waits
            hold = 1.6 if is_last_q else 0.4
            _add_kernel(n, fps, t1 - 0.35, [0, 0.35, 0.35 + hold, 0.35 + hold + 0.8], [0, 1, 1, 0], -0.010, nod)
            _add_kernel(n, fps, t1 - 0.35, [0, 0.35, 0.35 + hold, 0.35 + hold + 0.8], [0, 1, 1, 0], 4.0 * tilt_side, roll)
            _bump(n, fps, t1 - 0.2, 0.25, hold, 0.6, 0.55, brow_l)
            _bump(n, fps, t1 - 0.2 + lag / fps, 0.25, hold, 0.6, 0.55 * side_amp, brow_r)
        elif ph["pause_after"] > 0.3:
            # statement end: small settling nod
            _add_kernel(n, fps, t1 - 0.1, [0, 0.15, 0.45, 0.9], [0, 1, 0.6, 0], 0.009, nod)
        # blink at the end of a phrase (people blink at pauses)
        if ph["pause_after"] > 0.25 and rng.random() < 0.6:
            B.append([t1 + rng.uniform(0.06, 0.2), rng.uniform(0.9, 1.0)])
        # blink just before speaking after a long pause
        if ph["pause_before"] > 0.8 and rng.random() < 0.45:
            B.append([t0 - 0.12, rng.uniform(0.9, 1.0)])
    yaw_keys.append((last_t + 1, 0.0))

    # head direction curve through the keys (eased)
    yt = np.array([k[0] for k in yaw_keys])
    yv = np.array([k[1] for k in yaw_keys])
    tt = np.arange(n) / fps
    idx = np.clip(np.searchsorted(yt, tt, side="right") - 1, 0, len(yt) - 2)
    u = np.clip((tt - yt[idx]) / np.maximum(np.minimum(yt[idx + 1] - yt[idx], 0.9), 1e-6), 0, 1)
    u = 1 - (1 - u) ** 2.2
    u = u * u * (3 - 2 * u)
    yaw = yv[idx] + (yv[idx + 1] - yv[idx]) * u

    # ---- "no / never / don't": a tiny head shake; "yes / agree": a small nod (aligned to the voice's stress)
    acc_t = [a["t"] for a in accents]
    def snap(tw):
        near = [a for a in acc_t if abs(a - tw) < 0.35]
        return min(near, key=lambda a: abs(a - tw)) if near else tw
    last_shake = -9.0
    for tw, w, kind, last in words:
        if w in NEGATIVE and tw - last_shake > 2.0 and rng.random() < 0.65:
            ts = snap(tw)
            a_ = rng.uniform(0.012, 0.02) * liveliness * rng.choice([-1, 1])
            _add_kernel(n, fps, ts - 0.05, [0, 0.13, 0.32, 0.5, 0.75], [0, 1, -0.9, 0.4, 0], a_, yaw_g)
            last_shake = tw
        elif w in AFFIRM and rng.random() < 0.7:
            ts = snap(tw)
            _add_kernel(n, fps, ts + 0.05, *NOD_SHAPES["overshoot"], 0.016 * liveliness, nod)
    # lean in a little on the most important word of a sentence (strongest stress)
    for ac in accents:
        if ac["strong"] and rng.random() < 0.55:
            _add_kernel(n, fps, ac["t"], [-0.35, 0.05, 0.6, 1.5], [0, 1, 1, 0], 1.0, lean)

    # ---- expression from meaning
    for tw, w, kind, last in words:
        if w in POSITIVE:
            _bump(n, fps, tw + 0.05, 0.25, 0.45, 0.7, rng.uniform(0.45, 0.7), cheek)
            _bump(n, fps, tw + 0.05, 0.25, 0.45, 0.7, rng.uniform(0.18, 0.28), smile_add)
        elif w in YOU:
            _bump(n, fps, tw + 0.05, 0.2, 0.3, 0.6, rng.uniform(0.2, 0.35), cheek)
    for s in q_segs:   # inviting face after asking
        end = s["t0"] + s["dur"]
        _bump(n, fps, end + 0.5, 0.6, max(0.5, n / fps - end), 0.5, 0.6, cheek)
    squint = 0.16 * np.clip(cheek, 0, 1)      # real (Duchenne) smile: eyes narrow a little

    # ---- blinks: fill long gaps (about 25 per minute while speaking, ~19 in silence)
    def blink_times():
        return sorted(b[0] for b in B)
    bt = blink_times()
    cand = [0.0] + bt + [n / fps]
    for a, b in zip(cand[:-1], cand[1:]):
        t = a
        while b - t > 4.8:
            t += rng.uniform(2.2, 4.0)
            if b - t < 1.0:
                break
            B.append([t, rng.uniform(0.9, 1.0)])
    # double blinks now and then
    for t in blink_times():
        if rng.random() < 0.1:
            B.append([t + rng.uniform(0.24, 0.32), rng.uniform(0.8, 0.95)])
    # never blink ON a stressed word (the eyes must be open for the important words): move it just after
    keyw = [a["t"] for a in accents if a["z"] > 0.6]
    for b in B:
        for ka in keyw:
            if ka - 0.18 <= b[0] <= ka + 0.12:
                b[0] = ka + rng.uniform(0.22, 0.32)
    B.sort()
    kept = []
    for b in B:                                   # merge blinks that ended up on top of each other
        if kept and b[0] - kept[-1][0] < 0.2:
            continue
        kept.append(b)
    for t_, a_ in kept:
        _bump(n, fps, t_, 0.07, 0.02, 0.15, a_, blink)

    # ---- breathing at rest (long pauses / end hold): calm cycle every 3.6-4.8 s
    speaking = np.zeros(n)
    for ph in phrases:
        speaking[int(ph["t0"] * fps):int(ph["t1"] * fps) + 1] = 1
    rest = np.convolve(1 - speaking, np.ones(int(fps)) / fps, "same")
    per = rng.uniform(3.6, 4.8)
    breath += 0.005 * rest * (0.5 - 0.5 * np.cos(2 * np.pi * tt / per + rng.uniform(0, 6.28)))

    # ---- eyes: tiny fixation shifts (never perfectly still)
    t = 0.0
    mx, my = z(), z()
    cx = cy = 0.0
    while t < n / fps:
        i = int(t * fps)
        mx[i:] = cx
        my[i:] = cy
        cx, cy = rng.gauss(0, 0.012), rng.gauss(0, 0.008)
        t += rng.uniform(0.35, 1.1)
    away = np.clip(np.abs(gx) / 0.05, 0, 1)
    gx += mx * (1 - away)
    gy += my * (1 - away)
    lid = np.clip((gy - 0.01) / 0.06, 0, 1) * 0.28   # upper lid follows a downward look
    blink = np.maximum(np.clip(blink, 0, 1), np.maximum(lid, squint))

    return dict(brow_l=brow_l, brow_r=brow_r, concern=np.clip(concern, 0, 1), nod=nod, roll=roll,
                yaw=yaw, yaw_g=yaw_g, gx=gx, gy=gy, blink=blink, breath=breath, cheek=np.clip(cheek, 0, 1),
                smile_add=smile_add, speaking=speaking, dom=dom, lean=np.clip(lean, 0, 1))
