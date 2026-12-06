"""Real AI lip-sync with MuseTalk 1.5 (MIT licence, free, runs on a normal CPU - just slowly).

Only the parts needed for inference are used (no MuseTalk repo / mmpose install):
  * whisper-tiny  (MIT)  - turns the voice into sound features
  * sd-vae-ft-mse (MIT)  - turns face pictures into "latents" and back
  * MuseTalk UNet (MIT)  - redraws the lower half of the face to match the sound
Models (~3.9 GB) are downloaded once and cached by GitHub Actions.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import numpy as np

HF = "https://huggingface.co"
MODEL_FILES = {
    "musetalkV15/musetalk.json": f"{HF}/TMElyralab/MuseTalk/resolve/main/musetalkV15/musetalk.json",
    "musetalkV15/unet.pth": f"{HF}/TMElyralab/MuseTalk/resolve/main/musetalkV15/unet.pth",
    "sd-vae/config.json": f"{HF}/stabilityai/sd-vae-ft-mse/resolve/main/config.json",
    "sd-vae/diffusion_pytorch_model.bin": f"{HF}/stabilityai/sd-vae-ft-mse/resolve/main/diffusion_pytorch_model.bin",
    "whisper/config.json": f"{HF}/openai/whisper-tiny/resolve/main/config.json",
    "whisper/pytorch_model.bin": f"{HF}/openai/whisper-tiny/resolve/main/pytorch_model.bin",
    "whisper/preprocessor_config.json": f"{HF}/openai/whisper-tiny/resolve/main/preprocessor_config.json",
}


def model_dir():
    return Path(os.path.expanduser(os.environ.get("MUSETALK_DIR", "~/.cache/musetalk")))


def ensure_models(log=print):
    import requests
    d = model_dir()
    for rel, url in MODEL_FILES.items():
        p = d / rel
        if p.exists() and p.stat().st_size > 0:
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        log(f"   [lipsync] downloading {rel} (first run only)…")
        tmp = p.with_suffix(p.suffix + ".part")
        with requests.get(url, stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 22):
                    f.write(chunk)
        tmp.rename(p)
    return d


def available():
    try:
        import torch  # noqa: F401
        import diffusers  # noqa: F401
        import transformers  # noqa: F401
        return True
    except Exception:
        return False


class MuseTalk:
    def __init__(self, log=print):
        import torch
        from diffusers import AutoencoderKL, UNet2DConditionModel
        from transformers import AutoFeatureExtractor, WhisperModel
        self.torch = torch
        torch.set_grad_enabled(False)
        torch.set_num_threads(max(1, os.cpu_count() or 1))
        d = ensure_models(log)
        t = time.time()
        self.vae = AutoencoderKL.from_pretrained(d / "sd-vae").eval()
        self.scale = self.vae.config.scaling_factor
        cfg = json.loads((d / "musetalkV15/musetalk.json").read_text())
        cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
        with torch.device("meta"):
            unet = UNet2DConditionModel(**cfg)
        try:   # memory-mapped: weights are read from disk as needed (saves RAM)
            import mmap
            torch.serialization.set_default_mmap_options(mmap.MAP_SHARED)
        except Exception:
            pass
        sd = torch.load(d / "musetalkV15/unet.pth", map_location="cpu", mmap=True, weights_only=True)
        unet.load_state_dict(sd, assign=True)
        self.unet = unet.eval()
        self.fe = AutoFeatureExtractor.from_pretrained(d / "whisper")
        self.whisper = WhisperModel.from_pretrained(d / "whisper").eval()
        pe = torch.zeros(5000, 384)
        pos = torch.arange(0, 5000, dtype=torch.float).unsqueeze(1)
        div = torch.exp(torch.arange(0, 384, 2).float() * (-math.log(10000.0) / 384))
        pe[:, 0::2] = torch.sin(pos * div)
        pe[:, 1::2] = torch.cos(pos * div)
        self.pe = pe.unsqueeze(0)
        log(f"   [lipsync] models loaded in {time.time() - t:.0f}s")

    # ---- sound -> one feature block per video frame (same maths as MuseTalk)
    def audio_chunks(self, wav, sr, fps=25, pad_l=2, pad_r=2):
        torch = self.torch
        wav = np.asarray(wav, np.float32)
        if sr != 16000:
            n = int(len(wav) * 16000 / sr)
            wav = np.interp(np.linspace(0, len(wav) - 1, n), np.arange(len(wav)), wav).astype(np.float32)
        L = len(wav)
        feats = []
        for i in range(0, L, 30 * 16000):
            x = self.fe(wav[i:i + 30 * 16000], return_tensors="pt", sampling_rate=16000).input_features
            h = self.whisper.encoder(x, output_hidden_states=True).hidden_states
            feats.append(torch.stack(h, dim=2))
        wf = torch.cat(feats, dim=1)
        mult = 50 / fps
        n_frames = math.floor(L / 16000 * fps)
        wf = wf[:, :math.floor(L / 16000 * 50)]
        p = math.ceil(mult)
        wf = torch.cat([torch.zeros_like(wf[:, :p * pad_l]), wf, torch.zeros_like(wf[:, :p * 3 * pad_r])], 1)
        per = 2 * (pad_l + pad_r + 1)
        out = []
        for f in range(n_frames):
            a = math.floor(f * mult)
            out.append(wf[:, a:a + per])
        out = torch.cat(out, 0)                      # T, 10, 5, 384
        return out.reshape(out.shape[0], -1, out.shape[-1])   # T, 50, 384

    # ---- pictures
    def _to_tensor(self, img):
        x = self.torch.from_numpy(np.asarray(img, np.float32) / 255.0).permute(2, 0, 1)
        return (x - 0.5) / 0.5

    def encode_ref(self, crop256):
        """crop256: 256x256x3 RGB uint8 of the face. Returns the 8-channel UNet input."""
        torch = self.torch
        x = self._to_tensor(crop256)
        masked = x.clone()
        masked[:, 128:, :] = (0 - 0.5) / 0.5       # lower half hidden (MuseTalk mask)
        lat = self.vae.encode(torch.stack([masked, x])).latent_dist.sample() * self.scale
        return torch.cat([lat[0:1], lat[1:2]], dim=1)

    def generate(self, ref_latent, chunks, batch=4, log=print):
        """Returns a list of 256x256x3 RGB uint8 faces, one per audio chunk."""
        torch = self.torch
        res = []
        t0 = time.time()
        ts = torch.tensor([0])
        for i in range(0, len(chunks), batch):
            a = chunks[i:i + batch]
            a = a + self.pe[:, :a.shape[1], :]
            lat = ref_latent.repeat(a.shape[0], 1, 1, 1)
            pred = self.unet(lat, ts, encoder_hidden_states=a).sample
            img = self.vae.decode(pred / self.scale).sample
            img = ((img / 2 + 0.5).clamp(0, 1).permute(0, 2, 3, 1).numpy() * 255).round().astype(np.uint8)
            res.extend(list(img))
            if i == 0 or (i // batch) % 10 == 0:
                done = i + a.shape[0]
                log(f"   [lipsync] {done}/{len(chunks)} frames ({(time.time() - t0) / done:.1f}s per frame)")
        return res
