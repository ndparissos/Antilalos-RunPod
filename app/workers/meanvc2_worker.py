"""Worker για το MeanVC2 (zero-shot, φτιαγμένο για live). Τρέχει μέσα στον φάκελο του MeanVC2."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.getcwd()
sys.path.insert(0, os.path.join(ROOT, "runtime"))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
from worker_base import serve  # noqa: E402

HF_REPO = "ASLP-lab/MeanVC2"
FILES = {
    "fastu2pp_80ms.pt": "preprocess/ckpts/fastu2pp_80ms.pt",
    "fastu2pp_160ms.pt": "preprocess/ckpts/fastu2pp_160ms.pt",
    "meanvc2_120ms_40ms.safetensors": "ckpts/pretrained_models/meanvc2_120ms_40ms.safetensors",
    "meanvc2_40ms_40ms.safetensors": "ckpts/pretrained_models/meanvc2_40ms_40ms.safetensors",
    "vocos.pt": "ckpts/vocos/vocos.pt",
}
FINETUNE = "preprocess/ckpts/wavlm_large_finetune.pth"
WAVLM_CFG = "preprocess/ckpts/wavlm_large_cfg.pt"
WAVLM_LARGE_URL = "https://github.com/microsoft/unilm/releases/download/wavlm/WavLM-Large.pt"


def _download(url, dst, progress, label):
    import requests

    tmp = dst + ".part"
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        done = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if done % (50 << 20) < (1 << 20):
                    progress(stage=f"{label}: {done >> 20}/{total >> 20} MB")
    os.replace(tmp, dst)


def prepare(req, progress):
    import shutil

    import torch
    from huggingface_hub import hf_hub_download

    for name, rel in FILES.items():
        dst = os.path.join(ROOT, rel)
        if not os.path.exists(dst):
            progress(stage=f"Κατέβασμα MeanVC2: {name}")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy(hf_hub_download(HF_REPO, name), dst)
    ft = os.path.join(ROOT, FINETUNE)
    if not os.path.exists(ft):
        progress(stage="Κατέβασμα μοντέλου ομιλητή (WavLM, ~1.3 GB)…")
        try:
            shutil.copy(hf_hub_download("Dongchao/UniAudio", "wavlm_large_finetune.pth"), ft)
        except Exception:  # noqa: BLE001
            import gdown

            gdown.download(id="1-aE1NfzpRCLxA4GUxX9ITI3F9LlbtEGP", output=ft, quiet=True)
    cfg = os.path.join(ROOT, WAVLM_CFG)
    if not os.path.exists(cfg):
        # μόνο οι ρυθμίσεις (~10 KB) του WavLM-Large: κατεβαίνει το αρχείο, κρατάμε το cfg και το σβήνουμε
        big = os.path.join(ROOT, "preprocess/ckpts/wavlm_large.pt")
        progress(stage="Ρυθμίσεις WavLM (κατεβαίνει 1.2 GB και σβήνεται μετά)…")
        try:   # το αντίγραφο του s3prl στο Hugging Face (έχει το κλειδί "cfg")
            tmpdir = os.path.join(ROOT, "preprocess/ckpts/_wavlm")
            got = hf_hub_download("s3prl/converted_ckpts", "wavlm_large.pt", local_dir=tmpdir)
            shutil.move(got, big)
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:  # noqa: BLE001
            _download(WAVLM_LARGE_URL, big, progress, "WavLM-Large")
        ck = torch.load(big, map_location="cpu", weights_only=False)
        torch.save(ck.get("cfg", ck.get("config")), cfg)
        del ck
        os.remove(big)
    return {"ok": True}


# ================================================================ μηχανή
_r = {"runner": None, "model": None, "ref": None}


def _device():
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def runner(model="120ms", reference=None, steps=2):
    import torch

    if _r["runner"] is None or _r["model"] != model:
        _r["runner"] = None
        import run_rt

        class Runner(run_rt.VCRunner):
            ode_steps = 2

            def _vc_step(self, cond):
                n = max(1, int(self.ode_steps))
                dt = 1.0 / n
                with torch.no_grad():
                    x = torch.randn(1, cond.shape[1], 80, device=cond.device, dtype=cond.dtype)
                    if self.noise_cache is not None:
                        x[:, :self.block_size, :] = self.noise_cache
                    self.noise_cache = x[:, -self.block_size:, :].clone()
                    if self.vc_offset >= 4000:
                        self.vc_offset = 0
                        self.vc_kv_cache = None
                    pre = self.vc_kv_cache
                    for i in range(n):
                        t_val = 1.0 - i * dt
                        r_val = max(0.0, t_val - dt)
                        u, tmp = self.vc(x, torch.full((1,), t_val, device=cond.device),
                                         torch.full((1,), r_val, device=cond.device), cache=None, cond=cond,
                                         spks=self.vc_spk_emb, offset=self.vc_offset, is_inference=True,
                                         kv_cache=pre, gtm_kv=self.vc_gtm_kv)
                        x = x - dt * u
                        if i == n - 1:
                            self.vc_kv_cache = tmp
                    self.vc_offset += self.chunk_size
                    return x[:, :self.chunk_size, :].transpose(1, 2)

        print(f"Φόρτωση MeanVC2 ({model})…", flush=True)
        _r["runner"] = Runner(reference, device=_device(), model=model)
        _r["model"], _r["ref"] = model, reference
    r = _r["runner"]
    if reference and reference != _r["ref"]:
        from src.speaker import extract_embedding

        r.vc_spk_emb = extract_embedding(r.spk_model, reference, device=r.device)
        with torch.no_grad():
            r.vc_gtm_kv = r.vc.gtm(r.vc_spk_emb)
        _r["ref"] = reference
    r.ode_steps = int(steps)
    return r


def convert(req, progress):
    progress(stage="MeanVC2: μετατροπή…")
    r = runner(req.get("model", "120ms"), req["reference"], req.get("steps", 2))
    r.process_file(req["source"], req["output"])
    return {"sr": 16000}


# ================================================================ live
class _Stream:
    def __init__(self, r, req):
        import soxr

        self.r = r
        self.sr = int(req.get("samplerate", 48000))
        self.block = max(160, int(round(float(req.get("block_time", 0.16)) * self.sr)))
        self.rin = soxr.ResampleStream(self.sr, 16000, 1, dtype="float32")
        self.rout = soxr.ResampleStream(16000, self.sr, 1, dtype="float32")
        self.fifo = np.zeros(0, dtype=np.float32)
        self.threshold = float(req.get("silent_threshold", -60))
        r._init_cache()

    def process(self, x):
        x = np.asarray(x, dtype=np.float32)
        rms = float(np.sqrt(np.mean(x ** 2)) + 1e-9)
        if 20 * np.log10(rms) < self.threshold:
            x = np.zeros_like(x)
        t0 = time.perf_counter()
        x16 = self.rin.resample_chunk(x)
        y16 = self.r.process_chunk(x16.astype(np.float32)) if x16.size else None
        ms = (time.perf_counter() - t0) * 1000
        if y16 is not None and len(y16):
            y = self.rout.resample_chunk(np.asarray(y16, dtype=np.float32))
            self.fifo = np.concatenate([self.fifo, y.astype(np.float32)])
        n = x.size
        if self.fifo.size >= n:
            out, self.fifo = self.fifo[:n], self.fifo[n:]
        else:                                   # στην αρχή: σιωπή μέχρι να γεμίσει
            out = np.concatenate([np.zeros(n - self.fifo.size, dtype=np.float32), self.fifo])
            self.fifo = np.zeros(0, dtype=np.float32)
        if self.fifo.size > 4 * n:              # μην αφήνεις την καθυστέρηση να μαζεύεται
            self.fifo = self.fifo[-2 * n:]
        return out, ms, rms


_s = {"stream": None}


def rt_start(req, progress):
    progress(stage="Φόρτωση MeanVC2 για live…")
    r = runner(req.get("chunk", "120ms"), req["reference"], req.get("steps", 2))
    s = _s["stream"] = _Stream(r, req)
    t = []
    for _ in range(3):
        _, ms, _ = s.process(np.random.randn(s.block).astype(np.float32) * 0.01)
        t.append(ms)
    s.r._init_cache()
    s.fifo = np.zeros(0, dtype=np.float32)
    return {"block_frame": s.block, "warmup_ms": round(max(t), 1), "samplerate": s.sr, "device": _device()}


def rt_process(req, progress):
    import base64

    s = _s["stream"]
    if s is None:
        raise RuntimeError("Το live του MeanVC2 δεν έχει ξεκινήσει.")
    x = np.frombuffer(base64.b64decode(req["audio"]), dtype=np.float32)
    y, ms, rms = s.process(x)
    return {"audio": base64.b64encode(np.ascontiguousarray(y, dtype=np.float32).tobytes()).decode(),
            "ms": round(ms, 1), "vol": round(rms, 4)}


def rt_config(req, progress):
    s = _s["stream"]
    if s is None:
        raise RuntimeError("Το live του MeanVC2 δεν έχει ξεκινήσει.")
    if "steps" in req:
        s.r.ode_steps = int(req["steps"])
    if "silent_threshold" in req:
        s.threshold = float(req["silent_threshold"])
    if req.get("reference"):
        runner(_r["model"], req["reference"], s.r.ode_steps)
    return {"ok": True}


def rt_stop(req, progress):
    _s["stream"] = None
    return {"ok": True}


if __name__ == "__main__":
    serve({"prepare": prepare, "convert": convert, "ping": lambda r, p: {"pong": True},
           "rt_start": rt_start, "rt_process": rt_process, "rt_config": rt_config, "rt_stop": rt_stop})
