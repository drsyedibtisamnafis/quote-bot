"""Free "talking photo" for the Reel: makes one of Zoya's photos speak the voice-over.

Plain numpy + Pillow (no paid service, no GPU). Each photo comes with 478 face points
(measured once with Google's free MediaPipe face landmarker and saved in avatar_faces.json),
so the face is moved by its real structure instead of guessed boxes:
  * lips   - upper lip lifts, lower lip + chin + jaw drop, mouth opening with teeth/tongue,
             mouth corners pull in for "oo" and stretch for "ee"
  * face   - eyebrows lift on stressed words, cheeks + mouth corners rise into a smile
             at the end, natural blinks
  * head   - gentle nods with the speech + slow sway and breathing
  * spice  - every Reel uses a different photo (rotates) and a different "mood"
             (how much she smiles, how often her eyebrows move, how lively the head is)
Output: a PNG sequence of round badges that ffmpeg overlays on the Reel.
"""
from __future__ import annotations

import json
import math
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

BASE = Path(__file__).resolve().parent

# MediaPipe face-mesh point numbers
UP_IN = [191, 80, 81, 82, 13, 312, 311, 310, 415]
LO_IN = [95, 88, 178, 87, 14, 317, 402, 318, 324]
UP_OUT = [185, 40, 39, 37, 0, 267, 269, 270, 409]
LO_OUT = [146, 91, 181, 84, 17, 314, 405, 321, 375]
MID_UP = [78] + UP_IN + [308]
MID_LO = [78] + LO_IN + [308]
CORNERS = {61: -1, 78: -1, 291: 1, 308: 1}
CHIN = {152: 0.92, 148: 0.88, 377: 0.88, 176: 0.8, 400: 0.8, 18: 0.95, 200: 0.93, 199: 0.92,
        175: 0.92, 149: 0.6, 378: 0.6, 150: 0.4, 379: 0.4, 136: 0.25, 365: 0.25, 172: 0.1, 397: 0.1,
        57: 0.45, 287: 0.45, 43: 0.6, 273: 0.6, 106: 0.75, 335: 0.75, 182: 0.85, 406: 0.85}
CHEEKS = {205: 1.0, 425: 1.0, 50: 0.6, 280: 0.6, 207: 0.8, 427: 0.8, 216: 0.9, 436: 0.9}
BROWS = [70, 63, 105, 66, 107, 46, 53, 52, 65, 55, 300, 293, 334, 296, 336, 276, 283, 282, 295, 285]
BROW_INNER = {107, 55, 66, 65, 336, 285, 296, 295}
EYE_A_UP = [33, 246, 161, 160, 159, 158, 157, 173, 133]
EYE_A_LO = [33, 7, 163, 144, 145, 153, 154, 155, 133]
EYE_B_UP = [263, 466, 388, 387, 386, 385, 384, 398, 362]
EYE_B_LO = [263, 249, 390, 373, 374, 380, 381, 382, 362]
ANCHORS = [1, 2, 4, 5, 6, 168, 98, 327, 10, 151, 9, 234, 454, 127, 356, 93, 323, 132, 361,
           116, 345, 123, 352, 117, 346, 118, 347, 101, 330, 100, 329, 111, 340, 31, 261,
           228, 448, 229, 449, 230, 450, 129, 358, 64, 294, 108, 337, 69, 299] + EYE_A_UP + EYE_A_LO[1:-1] + EYE_B_UP + EYE_B_LO[1:-1]


# ---------------------------------------------------------------- audio -> motion
def _features(track, sr, fps, n):
    hop = sr / fps
    win = int(hop * 2)
    rms, cen = np.zeros(n), np.zeros(n)
    w = np.hanning(win)
    freqs = np.fft.rfftfreq(win, 1 / sr)
    band = (freqs > 150) & (freqs < 5000)
    for i in range(n):
        a = max(0, int(i * hop - win / 4))
        seg = track[a:a + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        rms[i] = math.sqrt(float(np.mean(seg ** 2)))
        if rms[i] > 1e-4:
            spec = np.abs(np.fft.rfft(seg * w))
            cen[i] = float((spec[band] * freqs[band]).sum() / (spec[band].sum() + 1e-9))
    voiced = rms > 1e-3
    ref = np.percentile(rms[voiced], 92) if voiced.any() else 1.0
    loud = np.clip(rms / (ref + 1e-9), 0, 1.3)
    target = np.clip((loud - 0.07) / 0.85, 0, 1) ** 0.75
    open_ = np.zeros(n)
    for i in range(1, n):          # opens fast, closes a little slower (like real speech)
        k = 0.72 if target[i] > open_[i - 1] else 0.5
        open_[i] = open_[i - 1] + (target[i] - open_[i - 1]) * k
    c = cen.copy()
    if voiced.any():
        lo, hi = np.percentile(c[voiced], 15), np.percentile(c[voiced], 85)
        c = np.clip((c - lo) / (hi - lo + 1e-9), 0, 1)
    wid = np.where(open_ > 0.05, -1 + 2 * c, 0.0)   # -1 = "oo" (narrow) .. +1 = "ee" (wide)
    for i in range(1, n):
        wid[i] = wid[i - 1] + (wid[i] - wid[i - 1]) * 0.35
    slow = np.zeros(n)
    for i in range(1, n):
        slow[i] = slow[i - 1] + (loud[i] - slow[i - 1]) * 0.08
    return open_, wid, loud, slow


def _envelope(n, starts, rise, hold, fall, amps):
    e = np.zeros(n)
    for s, a in zip(starts, amps):
        for k in range(rise + hold + fall):
            i = s + k
            if i >= n:
                break
            v = k / rise if k < rise else 1.0 if k < rise + hold else 1 - (k - rise - hold) / fall
            e[i] = max(e[i], a * (0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, v)))))
    return e


# ---------------------------------------------------------------- helpers
def _sample(img, xs, ys):
    H, W = img.shape[:2]
    x0 = np.clip(np.floor(xs).astype(np.int32), 0, W - 2)
    y0 = np.clip(np.floor(ys).astype(np.int32), 0, H - 2)
    tx = np.clip(xs - x0, 0, 1)
    ty = np.clip(ys - y0, 0, 1)
    if img.ndim == 3:
        tx, ty = tx[..., None], ty[..., None]
    a = img[y0, x0] * (1 - tx) + img[y0, x0 + 1] * tx
    b = img[y0 + 1, x0] * (1 - tx) + img[y0 + 1, x0 + 1] * tx
    return a * (1 - ty) + b * ty


class _Field:
    """Smooth displacement field through control points (normalised Gaussian weights:
    never overshoots), evaluated on a coarse grid."""

    def __init__(self, ctrl, sigma, gx, gy):
        P = np.asarray(ctrl, np.float64)
        G = np.stack([gx.ravel(), gy.ravel()], 1)
        g2 = ((G[:, None, :] - P[None, :, :]) ** 2).sum(-1)
        Phi = np.exp(-g2 / (2 * sigma ** 2))
        self.Phi = (Phi / (Phi.sum(1, keepdims=True) + 0.05)).astype(np.float32)
        self.shape = gx.shape

    def eval(self, disp):
        return (self.Phi @ np.asarray(disp, np.float32)).reshape(self.shape + (2,))


def load_faces(acfg=None):
    """the photo list of this channel (config: avatar.faces_file, default avatar_faces.json)"""
    p = BASE / ((acfg or {}).get("faces_file") or "avatar_faces.json")
    return json.loads(p.read_text()) if p.exists() else []


def pick_photo(faces, acfg, now=None):
    """Different photo every Reel: rotates through the list by posting slot (morning/evening)."""
    if not faces:
        return None
    if acfg.get("photo_order", "rotate") == "random":
        return random.choice(faces)
    now = now or datetime.now(timezone(timedelta(hours=5, minutes=30)))
    slot = now.date().toordinal() * 2 + (1 if now.hour >= 13 else 0)
    return faces[slot % len(faces)]


# ---------------------------------------------------------------- free backdrop photo behind her
def pick_backdrop(acfg, rng):
    """Download one free photo (Unsplash, via picsum.photos - free for any use, no key) for behind her.
    A different one every Reel. Returns a PIL image or None (then her original room stays)."""
    if acfg.get("backdrop", "photos") != "photos":
        return None
    ids = [str(i) for i in acfg.get("backdrop_ids", [])]
    if not ids:
        return None
    rng.shuffle(ids)
    cache = BASE / "downloads" / "backdrops"
    cache.mkdir(parents=True, exist_ok=True)
    for pid in ids[:4]:
        f = cache / f"{pid}.jpg"
        try:
            if not f.exists() or f.stat().st_size < 5000:
                import requests
                r = requests.get(f"https://picsum.photos/id/{pid}/900/900", timeout=25)
                r.raise_for_status()
                f.write_bytes(r.content)
            im = Image.open(f).convert("RGB")
            print(f"   [avatar] backdrop: free photo #{pid}")
            return im
        except Exception as e:
            print(f"   [avatar] backdrop #{pid} failed: {e}")
    return None


# ---------------------------------------------------------------- the face rig
class FaceRig:
    def __init__(self, face, acfg, backdrop=None):
        src = Image.open(BASE / face["file"]).convert("RGB")
        pts = np.asarray(face["pts"], np.float64)
        eA = pts[[33, 133]].mean(0)
        eB = pts[[263, 362]].mean(0)
        eu = (eB - eA) / np.linalg.norm(eB - eA)
        ev = np.array([-eu[1], eu[0]])
        mid = (eA + eB) / 2
        fh = float((pts[152] - mid) @ ev)                 # eyes -> chin
        self.eu, self.ev, self.fh = eu, ev, fh
        # crop (a bit bigger than the circle so the head can move); pad with edge pixels
        c = mid + ev * fh * float(acfg.get("face_center", 0.42))
        self.vis = fh * float(acfg.get("face_zoom", 2.2))
        side = int(self.vis * 1.2)
        ox, oy = int(c[0] - side / 2), int(c[1] - side / 2)
        arr = np.asarray(src).astype(np.float32)
        pad = side
        arr = np.pad(arr, ((pad, pad), (pad, pad), (0, 0)), mode="symmetric")   # mirror (no streaks)
        self.img = arr[oy + pad:oy + pad + side, ox + pad:ox + pad + side].copy()
        self.ox, self.oy = ox, oy
        self.person = None                              # person mask (1 = her, 0 = room) if available
        if face.get("mask") and (BASE / face["mask"]).exists():
            m = np.asarray(Image.open(BASE / face["mask"]).convert("L").resize(src.size)).astype(np.float32) / 255
            m = np.clip((m - 0.5) / 0.3, 0, 1)            # a little tighter: no room pixels at the hijab edge
            m = m * m * (3 - 2 * m)                     # crisp 0..1 (the model never says exactly 0)
            m = np.pad(m, pad, mode="symmetric")
            self.person = m[oy + pad:oy + pad + side, ox + pad:ox + pad + side].copy()
            # outside the photo (left/right) above the shoulders there is no real her: show the backdrop there
            W = src.size[0]
            X = ox + np.arange(side)
            Y = oy + np.arange(side)
            out_x = ((X < 0) | (X >= W)).astype(np.float32)
            out_x = np.convolve(np.pad(out_x, 6, mode="edge"), np.ones(13) / 13, "valid")
            keep = np.clip((Y - (pts[152][1] + 0.25 * fh)) / (0.35 * fh), 0, 1)   # shoulders may continue
            self.person *= 1 - out_x[None, :] * (1 - keep[:, None])
        self.backdrop = None
        if backdrop is not None and self.person is not None:
            from PIL import ImageFilter
            bw, bh = backdrop.size
            sc = side / min(bw, bh)
            bd = backdrop.resize((max(side, int(bw * sc + 0.5)), max(side, int(bh * sc + 0.5))), Image.LANCZOS)
            l, t = (bd.width - side) // 2, (bd.height - side) // 2
            bd = bd.crop((l, t, l + side, t + side))
            bd = bd.filter(ImageFilter.GaussianBlur(float(acfg.get("backdrop_blur", 0.006)) * side))   # soft, like a phone portrait
            self.backdrop = np.asarray(bd).astype(np.float32)
            pm = self.person[..., None]
            self.img = self.img * pm + self.backdrop * (1 - pm)
        self.side = side
        self.P = pts - np.array([ox, oy])
        P = self.P
        # local face coordinates
        self.c0 = P[[33, 133, 263, 362]].mean(0)
        uv = self.uv(P[:, 0], P[:, 1])
        self.U, self.V = uv
        # lip line (between the lips) in face coordinates
        mu = (self.U[MID_UP] + self.U[MID_LO]) / 2
        mv = (self.V[MID_UP] + self.V[MID_LO]) / 2
        o = np.argsort(mu)
        self.line_u, self.line_v = mu[o], mv[o]
        self.mouth_c = (self.U[61] + self.U[291]) / 2
        self.mouth_hw = abs(self.U[291] - self.U[61]) / 2
        # working region around mouth / cheeks / brows
        idx = list(CHIN) + list(CHEEKS) + BROWS + UP_OUT + LO_OUT
        x1, y1 = P[idx].min(0) - fh * 0.18
        x2, y2 = P[idx].max(0) + fh * 0.18
        self.box = (max(0, int(x1)), max(0, int(y1)), min(side, int(x2)), min(side, int(y2)))
        bx1, by1, bx2, by2 = self.box
        ys, xs = np.mgrid[by1:by2, bx1:bx2].astype(np.float32)
        self.xs, self.ys = xs, ys
        self.pu, self.pv = self.uv(xs, ys)
        step = 4.0
        self.step = step
        gy, gx = np.mgrid[by1:by2 + step:step, bx1:bx2 + step:step].astype(np.float64)
        self.gfx = (xs - bx1) / step
        self.gfy = (ys - by1) / step
        sig = fh * float(acfg.get("softness", 0.09))
        corner_ids = list(CORNERS)
        shared = list(CHIN) + corner_ids + list(CHEEKS) + BROWS + ANCHORS
        self.low_ids = LO_IN + LO_OUT + shared      # lower half of the mouth + whole face
        self.up_ids = UP_IN + UP_OUT + shared       # upper half of the mouth + whole face
        self.f_low = _Field(P[self.low_ids], sig, gx, gy)
        self.f_up = _Field(P[self.up_ids], sig, gx, gy)
        self.eyes = [self._eye_prep(EYE_A_UP, EYE_A_LO), self._eye_prep(EYE_B_UP, EYE_B_LO)]
        self.irises = []
        if len(P) >= 478:
            for up, lo, ci, ring_ids in ((EYE_A_UP, EYE_A_LO, 468, [469, 470, 471, 472]),
                                         (EYE_B_UP, EYE_B_LO, 473, [474, 475, 476, 477])):
                self.irises.append(self._iris_prep(up, lo, ci, ring_ids))
        self.pivot = tuple(P[152] + ev * fh * 0.35)
        self.open_frac = float(acfg.get("open_frac", 0.15))

    def uv(self, x, y):
        dx, dy = x - self.c0[0], y - self.c0[1]
        return dx * self.eu[0] + dy * self.eu[1], dx * self.ev[0] + dy * self.ev[1]

    def _iris_prep(self, up, lo, ci, ring_ids):
        P = self.P
        poly = P[up + lo[::-1]]
        x1, y1 = poly.min(0) - 3
        x2, y2 = poly.max(0) + 3
        box = (max(0, int(x1)), max(0, int(y1)), int(x2) + 1, int(y2) + 1)
        w, h = box[2] - box[0], box[3] - box[1]
        m = Image.new("L", (w * 4, h * 4), 0)
        ImageDraw.Draw(m).polygon([((x - box[0]) * 4, (y - box[1]) * 4) for x, y in poly], fill=255)
        m = np.asarray(m.resize((w, h), Image.LANCZOS)).astype(np.float32) / 255
        ys, xs = np.mgrid[box[1]:box[3], box[0]:box[2]].astype(np.float32)
        c = P[ci]
        r = float(np.mean(np.linalg.norm(P[ring_ids] - c, axis=1)))
        g = np.exp(-((xs - c[0]) ** 2 + (ys - c[1]) ** 2) / (2 * (1.9 * r) ** 2)).astype(np.float32)
        ew = float(np.linalg.norm(P[up[0]] - P[up[-1]]))
        return dict(box=box, mask=m[..., None], xs=xs, ys=ys, g=g, ew=ew)

    def _gaze(self, img, gx, gy):
        """Move the irises a little (look aside / keep eye contact while the head turns)."""
        for e in self.irises:
            x1, y1, x2, y2 = e["box"]
            dx, dy = gx * e["ew"], gy * e["ew"]
            src = _sample(img, e["xs"] - dx * e["g"], e["ys"] - dy * e["g"])
            reg = img[y1:y2, x1:x2]
            img[y1:y2, x1:x2] = reg * (1 - e["mask"]) + src * e["mask"]

    def _eye_prep(self, up, lo):
        P = self.P
        pts = P[up + lo]
        x1, y1 = pts.min(0) - self.fh * 0.06
        x2, y2 = pts.max(0) + self.fh * 0.06
        y1 -= self.fh * 0.14                           # room for the upper lid that slides down
        x1, y1 = max(0, x1), max(0, y1)
        box = (int(x1), int(y1), int(x2) + 1, int(y2) + 1)
        ys, xs = np.mgrid[box[1]:box[3], box[0]:box[2]].astype(np.float32)
        pu, pv = self.uv(xs, ys)
        uu, vu = self.U[up], self.V[up]
        ul, vl = self.U[lo], self.V[lo]
        o1, o2 = np.argsort(uu), np.argsort(ul)
        top = np.interp(pu, uu[o1], vu[o1])
        bot = np.interp(pu, ul[o2], vl[o2])
        umin, umax = uu.min(), uu.max()
        edge = np.clip(np.minimum(pu - umin, umax - pu) / (0.10 * (umax - umin)), 0, 1)
        # landmarks sit inside the lash line: cover a little more so no iris peeks through
        mid = np.clip(1 - ((pu - (umin + umax) / 2) / (0.5 * (umax - umin) + 1e-6)) ** 2, 0, 1)
        top = top - self.fh * 0.022 * mid
        bot = bot + self.fh * 0.028 * mid
        # lid colour: skin just under the lower lid
        sv = bot + self.fh * 0.05
        sx = self.c0[0] + pu * self.eu[0] + sv * self.ev[0]
        sy = self.c0[1] + pu * self.eu[1] + sv * self.ev[1]
        skin = _sample(self.img, sx, sy)
        k = max(1, int(self.fh * 0.02))
        skin = (np.roll(skin, k, 1) + skin + np.roll(skin, -k, 1)) / 3
        return dict(box=box, pu=pu, pv=pv, top=top, bot=bot, edge=edge, skin=skin)

    # ------------------------------------------------------------ one frame
    def frame(self, o, wid, smile, brow, blink, gx=0.0, gy=0.0, brow2=None, concern=0.0, cheek=0.0, base=None):
        """brow = eyebrow lift of side A (or both), brow2 = side B (faces are never perfectly symmetric),
        concern = inner brows up (soft, caring face), cheek = cheeks lift (warm, real smile),
        base = start image (e.g. with the AI lips already in it)."""
        img = (self.img if base is None else base).copy()
        brow2 = brow if brow2 is None else brow2
        eu, ev, fh = self.eu, self.ev, self.fh
        A = self.open_frac * fh * o
        Uup = 0.22 * A
        s = (self.U - self.mouth_c) / self.mouth_hw
        prof = np.clip(1 - s ** 2, 0, 1) ** 0.6

        def vec(a, b):   # a along eu, b along ev
            return a * eu + b * ev

        corner = {}
        for i, sgn in CORNERS.items():
            out = (0.08 * wid * self.mouth_hw) + 0.04 * fh * smile
            corner[i] = vec(sgn * out, -0.05 * fh * smile + 0.12 * A)
        cheek_amt = cheek
        cheek = {i: vec(0.0, -(0.04 * smile + 0.03 * cheek_amt) * fh * w) for i, w in CHEEKS.items()}

        def brow_vec(i):
            k = BROWS.index(i)
            b = brow if k < 10 else brow2
            sgn = -1.0 if k < 10 else 1.0           # towards the middle of the face
            inner = 1.0 if i in BROW_INNER else 0.0
            return vec(-sgn * 0.010 * fh * concern * inner, -0.04 * fh * b - 0.032 * fh * concern * inner)

        dl = []
        for i in self.low_ids:
            if i in corner:
                dl.append(corner[i])
            elif i in cheek:
                dl.append(cheek[i])
            elif i in LO_IN:
                dl.append(vec(0.06 * wid * s[i] * self.mouth_hw, A * prof[i]))
            elif i in LO_OUT:
                dl.append(vec(0.06 * wid * s[i] * self.mouth_hw, A * (0.25 + 0.7 * prof[i])))
            elif i in CHIN:
                dl.append(vec(0, A * CHIN[i]))
            elif i in BROWS:
                dl.append(brow_vec(i))
            else:
                dl.append(vec(0, 0))
        du = []
        for i in self.up_ids:
            if i in corner:
                du.append(corner[i])
            elif i in cheek:
                du.append(cheek[i])
            elif i in UP_IN:
                du.append(vec(0.06 * wid * s[i] * self.mouth_hw, -Uup * prof[i]))
            elif i in UP_OUT:
                du.append(vec(0.06 * wid * s[i] * self.mouth_hw, -0.7 * Uup * prof[i]))
            elif i in BROWS:
                du.append(brow_vec(i))
            elif i in CHIN:
                du.append(vec(0, A * CHIN[i]))
            else:
                du.append(vec(0, 0))

        if o > 0.01 or abs(smile) > 0.01 or brow > 0.01 or brow2 > 0.01 or abs(wid) > 0.01 or concern > 0.01 or cheek_amt > 0.01:
            self._warp(img, self.f_low.eval(dl), self.f_up.eval(du), A, Uup)
        if self.irises and (abs(gx) > 0.003 or abs(gy) > 0.003):
            self._gaze(img, gx, gy)
        if blink > 0.04:
            for e in self.eyes:
                self._blink(img, e, blink)
        return img

    def _warp(self, img, Dl, Du, A, Uup):
        bx1, by1, bx2, by2 = self.box
        dl = _sample(Dl, self.gfx, self.gfy)
        du = _sample(Du, self.gfx, self.gfy)
        xs, ys = self.xs, self.ys
        lx, ly = xs - dl[..., 0], ys - dl[..., 1]
        ux, uy = xs - du[..., 0], ys - du[..., 1]
        lu, lv = self.uv(lx, ly)
        uu, uv_ = self.uv(ux, uy)
        low_ok = lv >= np.interp(lu, self.line_u, self.line_v)
        up_ok = uv_ < np.interp(uu, self.line_u, self.line_v)
        p_below = self.pv >= np.interp(self.pu, self.line_u, self.line_v)
        use_low = np.where(p_below, low_ok, low_ok & ~up_ok)
        use_up = ~use_low & up_ok
        line_p = np.interp(self.pu, self.line_u, self.line_v)
        sabs = np.abs((self.pu - self.mouth_c) / self.mouth_hw)
        g = (np.clip((1.1 - sabs) / 0.25, 0, 1) *
             np.clip((0.3 * self.fh - np.abs(self.pv - line_p)) / (0.1 * self.fh), 0, 1))
        gap = ~use_low & ~use_up & (g > 0.5)
        use_low = use_low | (~use_up & ~gap & p_below)
        sx = np.where(use_low, lx, ux)
        sy = np.where(use_low, ly, uy)
        out = _sample(img, sx, sy)
        # away from the mouth: one smooth blended field (no seams)
        wl = np.clip(0.5 + (self.pv - line_p) / (0.12 * self.fh), 0, 1)[..., None]
        db = dl * wl + du * (1 - wl)
        outb = _sample(img, xs - db[..., 0], ys - db[..., 1])
        gg = g[..., None]
        out = out * gg + outb * (1 - gg)
        if gap.any():
            ev = self.ev
            aloc = dl[..., 0] * ev[0] + dl[..., 1] * ev[1]
            uloc = -(du[..., 0] * ev[0] + du[..., 1] * ev[1])
            line = np.interp(self.pu, self.line_u, self.line_v)
            depth = np.clip((self.pv - (line - uloc)) / np.maximum(aloc + uloc, 0.5), 0, 1)
            sm = np.abs((self.pu - self.mouth_c) / self.mouth_hw)
            inner = (np.array([30, 6, 12], np.float32) * (1 - depth[..., None])
                     + np.array([92, 26, 34], np.float32) * depth[..., None])
            inner *= (1 - 0.35 * np.clip(sm - 0.5, 0, 1))[..., None]          # darker corners
            tw = np.clip((aloc + uloc - 0.03 * self.fh) / (0.05 * self.fh), 0, 1)
            teeth = tw * (depth < 0.3) * np.clip((0.62 - sm) / 0.15, 0, 1)
            teeth = teeth * np.clip(1 - depth / 0.3, 0, 1) ** 0.4
            inner = inner * (1 - teeth[..., None] * 0.75) + np.array([222, 214, 206], np.float32) * teeth[..., None] * 0.75
            tongue = tw * np.clip((depth - 0.62) / 0.3, 0, 1) * np.clip((0.7 - sm) / 0.3, 0, 1) * 0.6
            inner = inner * (1 - tongue[..., None]) + np.array([165, 70, 80], np.float32) * tongue[..., None]
            m = gap.astype(np.float32)
            m = (m + np.roll(m, 1, 0) + np.roll(m, -1, 0) + np.roll(m, 1, 1) + np.roll(m, -1, 1)) / 5
            m = np.maximum(m, gap * 0.85)[..., None]
            out = out * (1 - m) + inner * m
        img[by1:by2, bx1:bx2] = out

    def _blink(self, img, e, b):
        """Real blink: the upper eyelid (skin + lashes) slides down over the eye."""
        x1, y1, x2, y2 = e["box"]
        reg = img[y1:y2, x1:x2]
        top, bot, pv, pu = e["top"], e["bot"], e["pv"], e["pu"]
        b = min(1.0, b)
        L = self.fh * 0.12                              # height of upper lid that moves
        E = top + (bot - top) * b                       # new lash line
        a0 = top - L
        span = np.maximum(E - a0, 1e-3)
        # pixels between a0 and E show the lid from a0..top stretched down
        sv = a0 + (pv - a0) * (L / span)
        sv = np.where(pv < a0, pv, sv)
        sx = self.c0[0] + pu * self.eu[0] + sv * self.ev[0]
        sy = self.c0[1] + pu * self.eu[1] + sv * self.ev[1]
        moved = _sample(self.img, sx, sy)
        inside = np.clip((E + 1.0 - pv) / 1.5, 0, 1) * (pv > a0 - 1)
        w = (inside * e["edge"])[..., None]
        # a touch of shade along the closed lash line
        lw = max(0.8, self.fh * 0.007)
        lash = np.exp(-((pv - E) / lw) ** 2) * (e["edge"] > 0.3) * max(0.0, b - 0.5) * 2 * 0.35
        out = reg * (1 - w) + moved * w
        out = out * (1 - lash[..., None]) + np.array([40, 26, 24], np.float32) * lash[..., None]
        img[y1:y2, x1:x2] = out


# ---------------------------------------------------------------- real AI lips (MuseTalk)
JAW68 = [127, 234, 93, 132, 58, 172, 136, 150, 149, 176, 148, 152, 377, 400, 378, 379, 365, 397,
         288, 361, 323, 454, 356]
LOWER_FACE = [132, 58, 172, 136, 150, 149, 176, 148, 152, 377, 400, 378, 379, 365, 397, 288, 361,
              425, 327, 2, 98, 205]


class _LipFix:
    """MuseTalk draws thinner, paler lips than her real photo, so the lips seemed to change size
    between talking (AI) and pauses (photo). This measures her REAL lips once (thickness of the upper
    and lower lip along the mouth + lip colour) and makes every AI frame's lips the same:
    lips are found by colour, each lip is stretched outward (the opening between the lips is kept)
    and the colour is matched. Plain numpy, works on the 256x256 AI face."""

    def __init__(self, ref256, pts256, strength=0.85):
        self.ok = False
        self.strength = float(strength)
        L = np.asarray(pts256, np.float64)
        c1, c2 = L[61], L[291]
        self.cx0, self.cx1 = float(min(c1[0], c2[0])), float(max(c1[0], c2[0]))
        self.mw = self.cx1 - self.cx0
        if self.mw < 20:
            return
        top = float(L[[0] + UP_OUT, 1].min())
        bot = float(L[[17] + LO_OUT, 1].max())
        self.roi = (int(max(0, self.cx0 - 0.3 * self.mw)), int(max(0, top - 0.45 * self.mw)),
                    int(min(256, self.cx1 + 0.3 * self.mw)), int(min(256, bot + 0.5 * self.mw)))
        self.ymid = float((L[13, 1] + L[14, 1]) / 2)
        ref = np.asarray(ref256, np.float32)
        m, x0, y0 = self._mask(ref)
        # her real lip line (between the lips) from the face points
        mu = np.concatenate([[L[78, 0]], L[UP_IN, 0], [L[308, 0]]])
        mv = (np.concatenate([[L[78, 1]], L[UP_IN, 1], [L[308, 1]]]) + np.concatenate([[L[78, 1]], L[LO_IN, 1], [L[308, 1]]])) / 2
        o = np.argsort(mu)
        line = np.interp(np.arange(x0, x0 + m.shape[1]), mu[o], mv[o]) - y0
        prof = self._profile(m, line)
        if prof is None:
            return
        u, yt, yiu, yil, yb = prof
        self.u = u
        self.tu0 = np.maximum(0, yiu - yt)
        self.tl0 = np.maximum(0, yb - yil)
        lm = m > 0.5
        self.col0 = ref[y0:y0 + m.shape[0], x0:x0 + m.shape[1]][lm].mean(0) if lm.sum() > 30 else None
        self.ok = self.col0 is not None and self.tu0.max() > 2

    def _mask(self, a):
        x0, y0, x1, y1 = self.roi
        reg = a[y0:y1, x0:x1]
        r, g, b = reg[..., 0], reg[..., 1], reg[..., 2]
        R = (r - g) / (r + g + b + 1) * 3
        sk, lp = np.percentile(R, 30), np.percentile(R, 97)
        m = np.clip((R - (sk + 0.5 * (lp - sk))) / (0.2 * (lp - sk) + 1e-6), 0, 1)
        m *= (reg.mean(-1) > 60)                       # not the black hijab / dark mouth inside
        # only near the mouth: an ellipse around it
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        cx = (self.cx0 + self.cx1) / 2
        e = ((xx - cx) / (0.65 * self.mw)) ** 2 + ((yy - self.ymid) / (0.42 * self.mw)) ** 2
        m *= np.clip((1.15 - e) / 0.15, 0, 1)
        return m, x0, y0

    def _profile(self, m, line=None):
        """Per column: top of upper lip, inner edge of upper lip, inner edge of lower lip, bottom of lower lip."""
        H, W = m.shape
        lip = m > 0.5
        cols = np.where(lip.sum(0) >= 3)[0]
        if len(cols) < 10:
            return None
        xa, xb = cols.min(), cols.max()
        n = xb - xa + 1
        yt, yiu, yil, yb = (np.full(n, np.nan) for _ in range(4))
        for k, x in enumerate(range(xa, xb + 1)):
            ys = np.where(lip[:, x])[0]
            if len(ys) < 2:
                continue
            t, bt = ys[0], ys[-1]
            gap = np.where(~lip[t:bt + 1, x])[0]
            if len(gap) >= 2:                          # mouth open: the gap between the lips
                runs = np.split(gap, np.where(np.diff(gap) > 1)[0] + 1)
                gr = max(runs, key=len)
                a_, b_ = t + gr[0], t + gr[-1]
            else:                                      # closed: lip line
                if line is not None:
                    a_ = b_ = float(np.clip(line[x], t, bt))
                else:
                    a_ = b_ = (t + bt) / 2
            yt[k], yiu[k], yil[k], yb[k] = t, a_, b_, bt
        ok = ~np.isnan(yt)
        if ok.sum() < 8:
            return None
        xs = np.arange(n)
        u = (xs + 0.5) / n
        out = []
        for arr in (yt, yiu, yil, yb):      # lip edges are smooth curves: robust polynomial fit
            uu, vv = u[ok], arr[ok]
            keep = np.ones(len(uu), bool)
            for _ in range(3):
                c = np.polyfit(uu[keep], vv[keep], 4)
                res = np.abs(np.polyval(c, uu) - vv)
                keep = res <= max(1.5, np.percentile(res, 80))
            out.append(np.polyval(np.polyfit(uu[keep], vv[keep], 4), u))
        # thickness never negative, inner edges in order
        out[0] = np.minimum(out[0], out[1])
        out[2] = np.maximum(out[2], out[1])
        out[3] = np.maximum(out[3], out[2])
        self._xa = xa
        return [u] + out

    def __call__(self, patch):
        if not self.ok:
            return patch
        a = np.asarray(patch, np.float32)
        m, x0, y0 = self._mask(a)
        prof = self._profile(m)
        if prof is None:
            return patch
        u, yt, yiu, yil, yb = prof
        xa = self._xa
        tu = np.maximum(0, yiu - yt)
        tl = np.maximum(0, yb - yil)
        s = self.strength
        # target = her real lip thickness (only ever thicker, at most ~1.8x the AI lip)
        tu_t = tu + s * np.clip(np.interp(u, self.u, self.tu0) - tu, 0, 0.8 * tu + 2)
        tl_t = tl + s * np.clip(np.interp(u, self.u, self.tl0) - tl, 0, 0.5 * tl + 2)
        H, W = m.shape
        reg = a[y0:y0 + H, x0:x0 + W]
        sy = np.tile(np.arange(H, dtype=np.float32)[:, None], (1, W))
        ys = np.arange(H, dtype=np.float32)
        for k in range(len(u)):
            x = xa + k
            ytp, ybp = yiu[k] - tu_t[k], yil[k] + tl_t[k]
            mu_, ml_ = 2.0 * (yt[k] - ytp) + 5, 2.0 * (ybp - yb[k]) + 5
            kd = [ytp - mu_, ytp, yiu[k], yil[k] + 1e-3, ybp, ybp + ml_]
            ks = [ytp - mu_, yt[k], yiu[k], yil[k] + 1e-3, yb[k], ybp + ml_]
            if not all(np.diff(kd) > 0):
                continue
            col = np.interp(ys, kd, ks)
            sy[:, x] = np.where((ys > kd[0]) & (ys < kd[-1]), col, ys)
        # fade the change out at the mouth corners (no seams)
        d = sy - ys[:, None]
        w = np.zeros(W, np.float32)
        w[xa:xa + len(u)] = np.clip(np.minimum(u, 1 - u) / 0.12, 0, 1)
        w = np.convolve(np.pad(w, 3, mode="edge"), np.ones(7) / 7, "valid")
        d = d * w[None, :]
        d = np.apply_along_axis(lambda c: np.convolve(np.pad(c, 2, mode="edge"), np.ones(5) / 5, "valid"), 1, d)
        sx = np.tile(np.arange(W, dtype=np.float32)[None, :], (H, 1))
        out = _sample(reg, sx, ys[:, None] + d)
        # colour: AI lips are paler than hers -> move their colour to her real lip colour
        m2 = _sample(m, sx, ys[:, None] + d)
        lm = m2 > 0.5
        if lm.sum() > 30:
            delta = (self.col0 - out[lm].mean(0)) * 0.8 * s
            mm = m2[..., None]
            mm = (mm + np.roll(mm, 1, 0) + np.roll(mm, -1, 0) + np.roll(mm, 1, 1) + np.roll(mm, -1, 1)) / 5
            out = out + delta[None, None, :] * mm
        a = a.copy()
        a[y0:y0 + H, x0:x0 + W] = np.clip(out, 0, 255)
        return a


class _LipWidth:
    """MuseTalk draws her mouth NARROWER than in her real photo (about 75-80 % of the width), so the
    lips looked smaller while she talks. This measures her real mouth width once and the AI mouth
    width over ALL frames (median), then widens every AI frame with ONE fixed, smooth stretch
    around the mouth. No colour masks and no per-frame guessing: nothing can smear or flicker."""

    def __init__(self, ref256, pts256, patches, strength=1.0, max_scale=1.3, thick=1.0):
        self.ok = False
        L = np.asarray(pts256, np.float64)
        self.cx = float((L[61, 0] + L[291, 0]) / 2)
        self.mw = float(abs(L[291, 0] - L[61, 0]))
        self.ymid = float((L[13, 1] + L[14, 1]) / 2)
        if self.mw < 20:
            return
        w0 = self._width(np.asarray(ref256, np.float32))
        keys = sorted(patches)
        ws = [self._width(np.asarray(patches[k], np.float32)) for k in keys[::max(1, len(keys) // 300)]]
        ws = np.array([w for w in ws if w == w and w > 0.3 * self.mw])
        if w0 != w0 or len(ws) < 5:
            return
        self.ratio = float(w0 / np.median(ws))
        sc = float(np.clip(self.ratio, 1.0, max_scale)) ** float(strength)
        self.scale = sc
        if sc < 1.02 and thick <= 1.0:
            return
        H = W = 256
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        a, b = 0.62 * self.mw, 1.05 * self.mw
        dx = xx - self.cx
        ax = np.abs(dx)
        t = np.clip((ax - a) / (b - a), 0, 1)
        t = t * t * (3 - 2 * t)                                   # smooth step
        # inside the mouth: stretched by sc; outside: smoothly back to no change (always monotonic)
        src = np.where(ax <= a, ax / sc, (a / sc) * (1 - t) + ax * t)
        # vertical: full effect on the lips (and an open jaw), fading out above and below
        dy = (yy - self.ymid) / self.mw
        wy = np.clip((0.62 - np.abs(np.where(dy < 0, dy * 1.25, dy))) / 0.3, 0, 1)
        wy = wy * wy * (3 - 2 * wy)
        xs = self.cx + np.sign(dx) * src
        self.xs = (xx + wy * (xs - xx)).astype(np.float32)
        # fuller lips: a small fixed vertical stretch around the lip line (fades out like above)
        th = float(thick)
        wv = np.clip((0.42 - np.abs(np.where(dy < 0, dy * 1.4, dy))) / 0.22, 0, 1)
        wv = wv * wv * (3 - 2 * wv) * (1 - t)
        self.ys = (yy - wv * (yy - self.ymid) * (1 - 1 / th)).astype(np.float32) if th > 1.0 else yy
        self.ok = True

    def _width(self, a):
        ya, yb = int(self.ymid - 0.06 * self.mw), int(self.ymid + 0.10 * self.mw)
        xa, xb = int(max(0, self.cx - 0.75 * self.mw)), int(min(256, self.cx + 0.75 * self.mw))
        reg = a[ya:yb, xa:xb]
        r, g, b = reg[..., 0], reg[..., 1], reg[..., 2]
        R = ((r - g) / (r + g + b + 1)).max(0)
        R = np.convolve(R, np.ones(3) / 3, "same")
        sk = np.median(np.r_[R[:8], R[-8:]])
        pk = np.percentile(R, 95)
        on = np.where(R > sk + 0.3 * (pk - sk))[0]
        return float(on.max() - on.min()) if len(on) > 2 else float("nan")

    def __call__(self, patch):
        if not self.ok:
            return patch
        return _sample(np.asarray(patch, np.float32), self.xs, self.ys)


class _Chain:
    def __init__(self, *f):
        self.f = [x for x in f if x is not None]

    def __call__(self, p):
        for f in self.f:
            p = f(p)
        return p


class _LazyLips:
    """dict-like: frame index -> lower-face patch (float32, face-box size), made on demand."""

    def __init__(self, raw, idx_all, step, orig, mask, size, fix=None):
        import bisect
        self.raw, self.size, self.step = raw, size, step
        self.fix = fix
        self.mw = mask[..., 0] > 0.5
        self.omean = orig[self.mw].mean(0) if self.mw.any() else None
        self.keys = set(idx_all)
        self.done = sorted(raw)
        self._bisect = bisect.bisect_left
        self._last = (None, None)

    def __contains__(self, i):
        return i in self.keys

    def _one(self, i):
        r = self.raw[i]
        if self.fix is not None:          # same lip size + colour as her real photo
            try:
                r = np.clip(self.fix(r), 0, 255).astype(np.uint8)
            except Exception:
                pass
        g = np.asarray(Image.fromarray(r).resize(self.size, Image.LANCZOS)).astype(np.float32)
        if self.omean is not None:
            g += (self.omean - g[self.mw].mean(0)) * 0.9
        return g

    def __getitem__(self, i):
        if self._last[0] == i:
            return self._last[1]
        if i in self.raw:
            g = self._one(i)
        else:   # skipped frame: soft blend of the two nearest AI frames
            j = self._bisect(self.done, i)
            a_, b_ = self.done[max(0, j - 1)], self.done[min(len(self.done) - 1, j)]
            if b_ - a_ > self.step * 2 or a_ == b_:      # gap between two speech parts: nearest frame
                g = self._one(a_ if i - a_ <= b_ - i else b_)
            else:
                u = (i - a_) / (b_ - a_)
                g = self._one(a_) * (1 - u) + self._one(b_) * u
        self._last = (i, g)
        return g


def _ai_mouth(rig, track, sr, acfg, log=print):
    if os.environ.get("LIPTEST_CFG"):                    # test-only: override settings from env (JSON)
        import json as _j
        acfg = dict(acfg); acfg.update(_j.loads(os.environ["LIPTEST_CFG"]))
    """Run MuseTalk on the still face. Returns (patches[25fps], weights[25fps], box, mask) or None."""
    import time
    from PIL import ImageFilter
    import lipsync
    t0 = time.time()
    P, fh = rig.P, rig.fh
    x1, x2 = P[JAW68, 0].min(), P[JAW68, 0].max()
    ny, y2 = P[5, 1], P[152, 1]
    y1 = ny - (y2 - ny)
    y2 = y2 + 0.05 * fh
    box = [int(max(0, x1)), int(max(0, y1)), int(min(rig.side, x2)), int(min(rig.side, y2))]
    bw, bh = box[2] - box[0], box[3] - box[1]
    base = Image.fromarray(np.clip(rig.img, 0, 255).astype(np.uint8))
    crop = np.asarray(base.crop(box).resize((256, 256), Image.LANCZOS))
    # where to paste: lower face (nose down to chin), soft edges
    m = Image.new("L", (rig.side, rig.side), 0)
    ImageDraw.Draw(m).polygon([tuple(P[i]) for i in LOWER_FACE], fill=255)
    m = m.filter(ImageFilter.MinFilter(max(3, int(fh * 0.04) | 1)))
    m = m.filter(ImageFilter.GaussianBlur(fh * 0.04))
    mask = np.asarray(m.crop(box)).astype(np.float32)[..., None] / 255.0

    mt = lipsync.MuseTalk(log=log)
    chunks = mt.audio_chunks(track, sr, fps=25)
    T = chunks.shape[0]
    # only spend time on frames where she is speaking
    hop = sr / 25
    rms = np.array([float(np.sqrt(np.mean(track[int(i * hop):int((i + 1) * hop)] ** 2) + 1e-12)) for i in range(T)])
    voiced = rms > max(1e-3, np.percentile(rms, 95) * 0.06)
    on = np.zeros(T, bool)
    for i in np.where(voiced)[0]:
        on[max(0, i - 3):i + 4] = True
    w = on.astype(np.float32)
    w = np.convolve(np.pad(w, 2, mode="edge"), np.ones(5) / 5, "valid")      # fade in/out
    idx_all = [i for i in range(T) if w[i] > 0]
    # long Reels: the AI draws every 2nd frame, the frames in between are blended (half the time)
    step = max(1, int(acfg.get("ai_frame_step", 1)))
    idx = idx_all[::step]
    if idx_all and idx[-1] != idx_all[-1]:
        idx.append(idx_all[-1])
    ref = mt.encode_ref(crop)
    batch = int(os.environ.get("MUSETALK_BATCH", acfg.get("ai_batch", 4)))
    budget = float(os.environ.get("AI_MAX_MINUTES", acfg.get("ai_max_minutes", 45))) * 60
    patches = {}
    t1 = time.time()
    cache_f = os.environ.get("MUSETALK_CACHE")          # testing only: reuse AI lips between test renders
    if cache_f and os.path.exists(cache_f):
        z = np.load(cache_f)
        patches = {int(k): z[k] for k in z.files}
        idx = []
        log(f"   [lipsync] {len(patches)} AI lip frames loaded from cache")
    for k in range(0, len(idx), batch):
        sel = idx[k:k + batch]
        outs = mt.generate(ref, chunks[sel], batch=len(sel), log=lambda *_: None)
        for i, o in zip(sel, outs):
            patches[i] = o
        done = k + len(sel)
        per = (time.time() - t1) / done
        if k == 0 or (k // batch) % 10 == 0:
            log(f"   [lipsync] {done}/{len(idx)} frames, {per:.1f}s per frame")
        if k == 0:
            t1, first = time.time(), done           # ignore warm-up of the first batch
        elif done - first >= 6:
            per = (time.time() - t1) / (done - first)
        if done - first >= 6 and per * (len(idx) - done) + (time.time() - t0) > budget:
            raise RuntimeError(f"too slow ({per:.1f}s per frame) - using the simple mouth instead")
    # small 256px faces are kept; each one is resized + colour matched only when its frame is drawn
    # (keeps memory low: a 60 s Reel has ~1100 lip frames)
    if cache_f and not os.path.exists(cache_f):
        np.savez(cache_f, **{str(k): v for k, v in patches.items()})
    if os.environ.get("LIPTEST_DUMP"):                   # test-only: save the reference face for offline tests
        np.savez(os.environ["LIPTEST_DUMP"], crop=crop, P=P, box=np.array(box))
    fix = None
    if acfg.get("lip_match", True):
        try:
            L256 = (P - np.array(box[:2], np.float64)) * np.array([256.0 / bw, 256.0 / bh])
            fix = _LipFix(crop, L256, float(acfg.get("lip_match_strength", 0.85)))
            log(f"   [lipsync] lip match: {'on' if fix.ok else 'off (lips not found)'}")
            fix = fix if fix.ok else None
        except Exception as e:
            log(f"   [lipsync] lip match skipped: {e}")
            fix = None
    if acfg.get("lip_width", False):          # v3: AI mouth as wide as her real mouth
        try:
            L256 = (P - np.array(box[:2], np.float64)) * np.array([256.0 / bw, 256.0 / bh])
            lw = _LipWidth(crop, L256, patches, float(acfg.get("lip_width_strength", 1.0)),
                           float(acfg.get("lip_width_max", 1.3)), float(acfg.get("lip_thick", 1.0)))
            if lw.ok:
                log(f"   [lipsync] mouth width: AI mouth widened x{lw.scale:.2f} (measured {lw.ratio:.2f})")
                fix = _Chain(lw, fix)
            else:
                log("   [lipsync] mouth width: no change needed")
        except Exception as e:
            log(f"   [lipsync] mouth width skipped: {e}")
    out = _LazyLips(patches, idx_all, step, rig.img[box[1]:box[3], box[0]:box[2]], mask, (bw, bh), fix)
    del mt, chunks, ref              # free the AI models before the video is put together
    try:
        import gc, ctypes
        gc.collect()
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass
    log(f"   [lipsync] AI lips done: {len(idx)} AI frames ({len(idx_all)} with blends) in {(time.time() - t0) / 60:.1f} min")
    return out, w, box, mask

# ---------------------------------------------------------------- natural (non-robotic) motion curves
def _keys_curve(n, fps, rng, gap, value_fn):
    """Move-and-hold curve: random key poses at irregular times, eased in/out (like a real person:
    she moves, rests a moment, moves again). Never periodic."""
    times, vals, t = [0.0], [value_fn(0)], 0.0
    while t < n / fps + 2:
        t += rng.uniform(*gap)
        times.append(t)
        vals.append(value_fn(len(vals)))
    times, vals = np.array(times), np.array(vals, np.float64)
    tt = np.arange(n) / fps
    idx = np.clip(np.searchsorted(times, tt, side="right") - 1, 0, len(times) - 2)
    t0, t1 = times[idx], times[idx + 1]
    u = np.clip((tt - t0) / np.maximum(t1 - t0, 1e-6), 0, 1)
    # ease that leaves early and arrives slowly (human motion is asymmetric)
    u = 1 - (1 - u) ** 2.2
    u = u * u * (3 - 2 * u)
    return vals[idx] + (vals[idx + 1] - vals[idx]) * u


def _jitter(n, fps, rng, amp, period=0.9):
    """Very small organic micro-motion (low-passed noise)."""
    k = max(3, int(period * fps))
    x = rng_normal(rng, n + 2 * k)
    ker = np.hanning(2 * k + 1)
    ker /= ker.sum()
    y = np.convolve(x, ker, "same")[k:k + n]
    return y / (np.std(y) + 1e-9) * amp


def rng_normal(rng, n):
    return np.array([rng.gauss(0, 1) for _ in range(n)])


def _natural_blinks(n, fps, rng, talk):
    """Human blink timing: irregular gaps (mostly 2-6 s), sometimes a double blink,
    preferably at a pause in speech. Fast close (~70 ms), slower open (~150 ms)."""
    starts, amps = [], []
    t = rng.uniform(0.6, 1.6)
    while t * fps < n:
        i = int(t * fps)
        # snap to a nearby pause (end of a phrase) if there is one
        lo, hi = max(0, i - int(0.5 * fps)), min(n - 1, i + int(0.5 * fps))
        if hi > lo:
            seg = talk[lo:hi]
            j = int(np.argmin(seg))
            if seg[j] < 0.35:
                i = lo + j
        starts.append(i)
        amps.append(rng.uniform(0.92, 1.0))
        if rng.random() < 0.15:                         # double blink
            starts.append(i + int(rng.uniform(0.22, 0.32) * fps))
            amps.append(rng.uniform(0.8, 1.0))
        t = i / fps + max(1.3, rng.lognormvariate(math.log(3.2), 0.35))
    rise = max(1, round(0.07 * fps))
    fall = max(2, round(0.15 * fps))
    return _envelope(n, starts, rise, 1, fall, amps)


# ---------------------------------------------------------------- head movement
def _smooth(n):
    return n * n * (3 - 2 * n)


def _remap(img, sx, sy):
    """Bilinear sample img (H,W,3 float) at source coords sx, sy (numpy only)."""
    h, w = img.shape[:2]
    sx = np.clip(sx, 0, w - 1.001)
    sy = np.clip(sy, 0, h - 1.001)
    x0 = sx.astype(np.int32)
    y0 = sy.astype(np.int32)
    fx = (sx - x0)[..., None]
    fy = (sy - y0)[..., None]
    a = img[y0, x0]
    b = img[y0, x0 + 1]
    c = img[y0 + 1, x0]
    d = img[y0 + 1, x0 + 1]
    return (a * (1 - fx) + b * fx) * (1 - fy) + (c * (1 - fx) + d * fx) * fy


def _boxblur(a, r):
    """Fast box blur (2D or 3D array) with radius r using cumulative sums."""
    r = max(1, int(r))
    out = a
    for ax in (0, 1):
        c = np.cumsum(np.pad(out, [(r + 1, r) if i == ax else (0, 0) for i in range(out.ndim)], mode="edge"), axis=ax)
        n = out.shape[ax]
        out = (np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax) - np.take(c, np.arange(0, n), axis=ax)) / (2 * r + 1)
    return out


def _clean_plate(img, person, fh):
    """The room without her: fill the person area from the surrounding background."""
    bgw = (person < 0.08).astype(np.float32)
    plate = img.copy()
    todo = person >= 0.08
    for r in (fh * 0.12, fh * 0.3, fh * 0.7, fh * 1.5, fh * 3.0):
        den = _boxblur(bgw, r)
        num = _boxblur(img * bgw[..., None], r)
        ok = todo & (den > 0.03)
        plate[ok] = (num[ok] / den[ok][:, None])
        todo &= ~ok
    if todo.any():
        plate[todo] = img[bgw > 0].mean(0) if bgw.any() else img.mean((0, 1))
    plate = _boxblur(plate, fh * 0.05) * (1 - bgw[..., None]) + img * bgw[..., None]
    return plate.astype(np.float32)


class HeadMover:
    """Moves only the head (face + hijab top); shoulders and the room stay still.
    roll = side tilt, nod = up/down, yaw = small left/right turn (face centre moves more than the outline)."""

    def __init__(self, rig):
        side, fh = rig.side, rig.fh
        P = rig.P
        ys, xs = np.mgrid[0:side, 0:side].astype(np.float32)
        self.xs, self.ys = xs, ys
        eu, ev = rig.eu, rig.ev
        eye = P[[33, 133, 263, 362]].mean(0)
        hc = eye + ev * fh * 0.15                       # head centre (a bit below the eyes)
        du = (xs - hc[0]) * eu[0] + (ys - hc[1]) * eu[1]
        dv = (xs - hc[0]) * ev[0] + (ys - hc[1]) * ev[1]
        # whole head = face + the complete hijab around it (top of the head and both sides)
        rv = np.where(dv < 0, fh * 1.45, fh * 1.05)       # up to the top of the hijab / down to below the chin
        r = np.sqrt((du / (fh * 1.18)) ** 2 + (dv / rv) ** 2)
        self.w = _smooth(np.clip((1.38 - r) / 0.38, 0, 1)).astype(np.float32)
        fc = (P[1] + eye) / 2                           # face centre (nose bridge)
        du2 = (xs - fc[0]) * eu[0] + (ys - fc[1]) * eu[1]
        dv2 = (xs - fc[0]) * ev[0] + (ys - fc[1]) * ev[1]
        r2 = np.sqrt((du2 / (fh * 0.55)) ** 2 + (dv2 / (fh * 0.75)) ** 2)
        self.w_in = _smooth(np.clip((1.4 - r2) / 0.9, 0, 1)).astype(np.float32)        # inner face (for turns)
        self.pivot = np.array(rig.pivot, np.float32)    # neck
        self.person = rig.person
        self.backdrop = rig.backdrop
        if self.backdrop is not None:   # she is cut out: she moves, the backdrop photo stays perfectly still
            chin = P[152]
            below = (xs - chin[0]) * ev[0] + (ys - chin[1]) * ev[1]          # distance below the chin
            self.shoulders = (self.person * np.clip((below - fh * 0.05) / (fh * 0.45), 0, 1)).astype(np.float32)
        elif self.person is not None:
            # she moves fully; the room right next to her head stretches a little, the rest stays still
            near = np.clip(_boxblur(self.person, fh * 0.22) * 2.2, 0, 1)
            near = _boxblur(np.maximum(self.person, near), fh * 0.05)
            self.w = (self.w * np.clip(near, 0, 1)).astype(np.float32)
        self.eu, self.ev, self.fh = eu.astype(np.float32), ev.astype(np.float32), fh

    def apply(self, img, roll_deg, nod, yaw, body=(0.0, 0.0), breath=0.0):
        a = math.radians(roll_deg)
        ca, sa = math.cos(a), math.sin(a)
        px, py = self.xs - self.pivot[0], self.ys - self.pivot[1]
        rx = ca * px - sa * py + self.pivot[0] - self.xs   # forward displacement of a rotation
        ry = sa * px + ca * py + self.pivot[1] - self.ys
        nx, ny = self.ev[0] * nod * self.fh, self.ev[1] * nod * self.fh
        yx, yy = self.eu[0] * yaw * self.fh, self.eu[1] * yaw * self.fh
        # the whole head (hijab included) turns; the face moves only a little extra (3D feel)
        dx = self.w * (rx + nx + 0.85 * yx) + self.w_in * 0.25 * yx
        dy = self.w * (ry + ny + 0.85 * yy) + self.w_in * 0.25 * yy
        if self.backdrop is not None:                   # she is cut out: her whole body can shift / breathe
            dx = dx + self.person * body[0] * self.fh
            dy = dy + self.person * body[1] * self.fh - self.shoulders * breath * self.fh
        sx, sy = self.xs - dx, self.ys - dy
        moved = _remap(img, sx, sy)
        if self.backdrop is None:
            return moved
        pm = _remap(self.person[..., None], sx, sy)
        return moved * pm + self.backdrop * (1 - pm)


# ---------------------------------------------------------------- main entry
def render_frames(track, sr, acfg, out_dir, n_frames, fps=30, seed=None, face=None, script=None):
    """Write out_dir/f00000.png ... (round talking badge, RGBA). Returns the ffmpeg frame pattern.
    script = [dict(kind, t0, dur, text)] = what she says when (for meaning-based expressions)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    face = face or pick_photo(load_faces(acfg), acfg)
    if face is None:
        raise RuntimeError(f"{acfg.get('faces_file') or 'avatar_faces.json'} missing")
    print(f"   [avatar] photo: {face['file']}")
    rig = FaceRig(face, acfg, backdrop=pick_backdrop(acfg, random.Random(seed if seed is not None else random.random())))

    # this Reel's "mood"
    mood = dict(smile_end=rng.uniform(0.45, 1.0), smile_talk=rng.uniform(0.0, 0.25),
                brow_rate=rng.uniform(0.35, 0.85), motion=rng.uniform(0.7, 1.2),
                gain=rng.uniform(0.95, 1.1))
    mood["motion"] *= float(acfg.get("head_motion", 1.0))

    n_voice = min(n_frames, int(len(track) / sr * fps) + 1)
    open_, wid, loud, slow = (np.zeros(n_frames) for _ in range(4))
    if n_voice > 1:
        fo, fw, fl, fs = _features(track, sr, fps, n_voice)
        open_[:n_voice], wid[:n_voice], loud[:n_voice], slow[:n_voice] = fo, fw, fl, fs
    open_ = np.clip(open_ * mood["gain"], 0, 1.1)
    # voice end = last loud frame
    loud_idx = np.where(loud > 0.1)[0]
    v_end = int(loud_idx[-1]) if len(loud_idx) else 0
    t = np.arange(n_frames)
    smile = np.where(t <= v_end, mood["smile_talk"],
                     mood["smile_talk"] + (mood["smile_end"] - mood["smile_talk"]) * np.clip((t - v_end) / (0.6 * fps), 0, 1))
    smile = smile * np.clip(t / (0.5 * fps), 0, 1) ** 0.5
    # eyebrows lift on stressed words
    starts, amps, last = [], [], -999
    for i in range(1, n_voice):
        if loud[i] - slow[i] > 0.38 and i - last > 0.9 * fps and rng.random() < mood["brow_rate"]:
            starts.append(i)
            amps.append(rng.uniform(0.5, 1.0))
            last = i
    brow = _envelope(n_frames, starts, 4, 7, 9, amps)
    # blinks: natural timing (see _natural_blinks)
    talk = np.convolve(np.pad((loud > 0.1).astype(np.float32), 12, mode="edge"), np.ones(25) / 25, "valid")[:n_frames]
    blink = _natural_blinks(n_frames, fps, rng, talk)

    size = int(acfg.get("size", 340))
    ring = max(6, size // 28)
    D = size - 2 * ring
    mask = Image.new("L", (D * 2, D * 2), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, D * 2 - 1, D * 2 - 1), fill=255)
    mask = mask.resize((D, D), Image.LANCZOS)
    ring_img = Image.new("RGBA", (size * 2, size * 2), (0, 0, 0, 0))
    ImageDraw.Draw(ring_img).ellipse((0, 0, size * 2 - 1, size * 2 - 1), fill=(255, 255, 255, 255))
    ring_img = ring_img.resize((size, size), Image.LANCZOS)

    ai = None
    if acfg.get("engine", "simple") == "musetalk":
        try:
            import lipsync
            if not lipsync.available():
                raise RuntimeError("torch/diffusers not installed")
            ai = _ai_mouth(rig, track, sr, acfg)
        except Exception as e:
            print(f"   [lipsync] AI lips not used: {e}")
            ai = None
    if ai:   # real lips come from the AI; the simple mouth stays closed, smile only at the end
        open_[:] = 0
        wid[:] = 0
        smile = np.where(t <= v_end, 0.0, smile)

    mo = mood["motion"]
    hm = float(acfg.get("head_move", 1.0)) * mo
    turn = float(acfg.get("head_turn", 1.0))
    mover = HeadMover(rig) if hm > 0 else None
    k = rig.fh / 200.0      # motion scaled to face size
    life = 0.55 + 0.45 * talk                          # calmer in pauses, livelier while talking

    # nods: a small down-and-back on stressed words (not every word, varied size)
    nod_st, nod_amp, last = [], [], -999
    for i in range(1, n_voice):
        if loud[i] - slow[i] > 0.25 and i - last > rng.uniform(0.45, 0.9) * fps and rng.random() < 0.8:
            nod_st.append(i)
            nod_amp.append(rng.uniform(0.5, 1.0))
            last = i
    nod_env = _envelope(n_frames, nod_st, 4, 2, 9, nod_amp)
    tilt = rng.choice([-1.0, 1.0])                     # her habit: tilts to one side on emphasis

    # head turns: right / left / right / left, with irregular timing and size, eased (no robotic rhythm)
    side = [rng.choice([-1.0, 1.0])]
    def yaw_key(j):
        if j == 0:
            return 0.0
        side[0] = -side[0] if rng.random() < 0.85 else side[0]
        return side[0] * rng.uniform(0.035, 0.11)
    yaw_c = _keys_curve(n_frames, fps, rng, (0.9, 2.1), yaw_key) * turn
    roll_c = _keys_curve(n_frames, fps, rng, (1.2, 2.6), lambda j: rng.gauss(0, 1.3))
    pitch_c = _keys_curve(n_frames, fps, rng, (1.4, 3.0), lambda j: rng.gauss(0, 0.007))
    # posture: now and then she settles / shifts her body a little
    body_x = _keys_curve(n_frames, fps, rng, (2.5, 5.0), lambda j: rng.gauss(0, 0.010))
    body_y = _keys_curve(n_frames, fps, rng, (2.5, 5.0), lambda j: rng.gauss(0, 0.005))
    bper = rng.uniform(3.6, 4.8)
    breath = 0.006 * (0.5 - 0.5 * np.cos(2 * np.pi * (np.arange(n_frames) / fps) / bper + rng.uniform(0, 6.28)))
    # eyes: mostly eye contact, short glances aside, and they stay on the camera while the head turns
    def gaze_key(j):
        if j > 0 and rng.random() < 0.22:
            return rng.choice([-1, 1]) * rng.uniform(0.06, 0.11)      # short glance aside
        return rng.gauss(0, 0.015)                                  # eye contact
    gaze_x = _keys_curve(n_frames, fps, rng, (0.7, 2.2), gaze_key)
    gaze_y = _keys_curve(n_frames, fps, rng, (0.7, 2.2), lambda j: rng.gauss(0, 0.012))
    jit = [_jitter(n_frames, fps, rng, a) for a in (0.25, 0.004, 0.0025)]
    cam = [_keys_curve(n_frames, fps, rng, (1.5, 3.5), lambda j: rng.gauss(0, 1.0)) for _ in range(3)]

    # ---- v9 "human" motion: driven by her voice pitch, pauses and words (see speech_motion.py)
    hum = None
    brow2 = brow
    concern = cheek = np.zeros(n_frames)
    yaw_g = np.zeros(n_frames)
    if acfg.get("human_motion", True) and n_voice > 1:
        try:
            import speech_motion
            an = speech_motion.analyze(track[:int(n_frames / fps * sr)], sr)
            hum = speech_motion.plan(an, n_frames, fps, rng, script, mood)
            print(f"   [avatar] human motion: {len(an['phrases'])} phrases, {len(an['accents'])} stressed words")
        except Exception as e:
            print(f"   [avatar] human motion not used: {e}")
            hum = None
    if hum is not None:
        brow, brow2 = hum["brow_l"], hum["brow_r"]
        concern, cheek = hum["concern"], hum["cheek"]
        blink = hum["blink"]
        nod_env = np.zeros(n_frames)                     # nods now come from the stressed words
        yaw_c = 0.55 * yaw_c + hum["yaw"] * turn         # head still turns right <-> left, now at phrase starts
        yaw_g = hum["yaw_g"]                             # head follows a glance (eyes lead ~70 ms)
        roll_c = 0.6 * roll_c
        pitch_c = 0.6 * pitch_c
        gaze_x, gaze_y = hum["gx"], hum["gy"]
        breath = hum["breath"]
        if ai:   # small warm smile while talking (only a hint, never over the AI lips' shape)
            smile = np.where(t <= v_end, 0.6 * hum["smile_add"] * (0.5 + mood["smile_end"]), smile)
        else:
            smile = smile + 0.6 * hum["smile_add"] * (t <= v_end)

    prev = None
    for i in range(n_frames):
        yaw = hm * (float(yaw_c[i]) * (0.75 + 0.25 * float(life[i])) + float(jit[2][i]))
        # keep eye contact while the head turns (eyes counter-move), plus glances
        ew = rig.irises[0]["ew"] if rig.irises else 1.0
        gx = float(gaze_x[i]) - 0.33 * 1.1 * yaw * rig.fh / max(ew, 1.0) if rig.irises else 0.0
        gy = float(gaze_y[i]) + 0.015 * float(nod_env[i])
        yaw = yaw + hm * float(yaw_g[i])                # head following the eyes (no eye counter-move)
        base, aj = None, None
        if ai:   # AI lips go in first, then brows / cheeks / smile are shaped on top
            patches, wts, box, amask = ai
            j = min(int(i * 25 / fps + 0.5), len(wts) - 1)
            if j in patches and wts[j] > 0:
                aj = (j, round(float(wts[j]), 3))
                base = rig.img.copy()
                reg = base[box[1]:box[3], box[0]:box[2]]
                a_ = amask * float(wts[j])
                base[box[1]:box[3], box[0]:box[2]] = reg * (1 - a_) + patches[j] * a_
        key = (round(float(open_[i]), 3), round(float(wid[i]), 2), round(float(smile[i]), 3),
               round(float(brow[i]), 3), round(float(brow2[i]), 3), round(float(concern[i]), 3),
               round(float(cheek[i]), 3), round(float(blink[i]), 2), round(gx, 3), round(gy, 3), aj)
        img = prev[1] if prev and prev[0] == key else rig.frame(float(open_[i]), float(wid[i]),
                                                               float(smile[i]), float(brow[i]), float(blink[i]),
                                                               gx, gy, brow2=float(brow2[i]),
                                                               concern=float(concern[i]),
                                                               cheek=float(cheek[i]), base=base)
        prev = (key, img)
        if mover is not None:
            roll = hm * (float(roll_c[i]) * float(life[i]) + float(jit[0][i]) + 0.45 * float(nod_env[i]) * tilt)
            nod = hm * (0.022 * float(nod_env[i]) + float(pitch_c[i]) + float(jit[1][i]) - 0.004 * float(talk[i]))
            if hum is not None:
                nod += hm * float(hum["nod"][i]) - 0.35 * float(breath[i])   # in-breath lifts the head a little
                roll += hm * float(hum["roll"][i])
            img = mover.apply(np.asarray(img, np.float32), roll, nod, yaw,
                              body=(hm * float(body_x[i]), hm * float(body_y[i])), breath=float(breath[i]))
        mo_cam = mo * float(acfg.get("camera_sway", 0.35))
        ang = mo_cam * 0.8 * float(cam[0][i])
        dx = mo_cam * k * 2.5 * float(cam[1][i])
        dy = mo_cam * k * 1.8 * float(cam[2][i])
        sc = 1 + 0.004 * float(cam[0][i]) * mo_cam
        if hum is not None:
            sc *= 1 + 0.014 * hm * float(hum["lean"][i])       # leans in slightly on the key word
        fr = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
        fr = fr.rotate(ang, resample=Image.BICUBIC, center=rig.pivot, translate=(dx, dy))
        v = rig.vis / sc
        c0 = (rig.side - v) / 2
        facei = fr.resize((D, D), Image.LANCZOS, box=(c0, c0, c0 + v, c0 + v))
        badge = ring_img.copy()
        badge.paste(facei, (ring, ring), mask)
        badge.save(out_dir / f"f{i:05d}.png", compress_level=1)
    return str(out_dir / "f%05d.png")
