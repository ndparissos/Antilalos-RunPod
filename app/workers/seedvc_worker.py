"""Worker για το Seed-VC (zero-shot φωνή & τραγούδι). Τρέχει μέσα στον φάκελο του Seed-VC."""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())

import soundfile as sf  # noqa: E402
from worker_base import serve  # noqa: E402

_w = None


def wrapper():
    global _w
    if _w is None:
        from seed_vc_wrapper import SeedVCWrapper

        print("Φόρτωση Seed-VC…", flush=True)
        _w = SeedVCWrapper()
    return _w


def prepare(req, progress):
    progress(stage="Κατέβασμα μοντέλων Seed-VC (~1.5 GB)…")
    wrapper()
    return {"ok": True}


_ft = {"voice": None, "sing": None}
BASE = {"voice": ("DiT_seed_v2_uvit_whisper_small_wavenet_bigvgan_pruned.pth",
                  "config_dit_mel_seed_uvit_whisper_small_wavenet.yml"),
        "sing": ("DiT_seed_v2_uvit_whisper_base_f0_44k_bigvgan_pruned_ft_ema.pth",
                 "config_dit_mel_seed_uvit_whisper_base_f0_44k.yml")}


def _apply_ft(w, kind, path, progress):
    """Βάζει στα μοντέλα του wrapper τα fine-tuned βάρη του δείγματος (ή επαναφέρει τα αρχικά)."""
    if _ft[kind] == path:
        return
    from hf_utils import load_custom_model_from_hf
    from modules.commons import load_checkpoint

    if path is None:
        path_ = load_custom_model_from_hf("Plachta/Seed-VC", BASE[kind][0], BASE[kind][1])[0]
    else:
        progress(stage="Seed-VC: φόρτωση της εκπαιδευμένης φωνής…")
        path_ = path
    model = w.model if kind == "voice" else w.model_f0
    model, _, _, _ = load_checkpoint(model, None, path_, load_only_params=True, ignore_modules=[], is_distributed=False)
    for key in model:
        model[key].eval()
        model[key].to(w.device)
    _ft[kind] = path


def convert(req, progress):
    w = wrapper()
    singing = bool(req.get("singing"))
    kind = "sing" if singing else "voice"
    ft = req.get(f"ft_{kind}")
    _apply_ft(w, kind, ft[0] if ft else None, progress)
    progress(stage="Seed-VC: μετατροπή…")
    gen = w.convert_voice(
        source=req["source"], target=req["reference"],
        diffusion_steps=int(req.get("steps", 30 if singing else 25)),
        length_adjust=float(req.get("length_adjust", 1.0)),
        inference_cfg_rate=float(req.get("cfg", 0.7)),
        f0_condition=singing,
        auto_f0_adjust=bool(req.get("auto_pitch", not singing)),
        pitch_shift=int(req.get("pitch", 0)),
        stream_output=False,
    )
    # η convert_voice είναι generator: με stream_output=False το αποτέλεσμα έρχεται στο StopIteration
    audio = None
    if hasattr(gen, "__next__"):
        try:
            while True:
                next(gen)
        except StopIteration as e:
            audio = e.value
    else:
        audio = gen
    if audio is None:
        raise RuntimeError("Το Seed-VC δεν έβγαλε ήχο.")
    sr = 44100 if singing else 22050
    sf.write(req["output"], audio, sr)
    return {"sr": sr}


# ================================================================ live (real-time)
# Το μικρό μοντέλο του Seed-VC για πραγματικό χρόνο (seed-uvit-tat-xlsr-tiny). Οι συναρτήσεις
# load_models / custom_infer φορτώνονται από το real-time-gui.py του ίδιου του Seed-VC.
_rt = None


def _rt_module():
    import importlib.util

    import torch

    spec = importlib.util.spec_from_file_location("seedvc_rt", os.path.join(os.getcwd(), "real-time-gui.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.device = torch.device("cuda" if torch.cuda.is_available() else
                              ("mps" if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available() else "cpu"))
    if mod.device.type == "cpu":    # χωρίς κάρτα: ο κώδικας του Seed-VC μετράει χρόνους με cuda.Event
        class _Ev:
            def __init__(self, *a, **k):
                pass

            def record(self):
                pass

            def elapsed_time(self, other):
                return 0.0

        torch.cuda.Event = _Ev
        torch.cuda.synchronize = lambda *a, **k: None
    return mod


class _Stream:
    """Ροή μπλοκ: buffers + SOLA crossfade, όπως το realtime GUI, χωρίς κάρτα ήχου."""

    def __init__(self, mod, model_set, req):
        import librosa
        import numpy as np
        import torch
        import torchaudio.transforms as tat

        self.mod, self.ms, self.np, self.torch, self.librosa = mod, model_set, np, torch, librosa
        self.dev = mod.device
        self.model_sr = model_set[-1]["sampling_rate"]
        self.sr = sr = int(req.get("samplerate", 48000))
        self.zc = zc = sr // 50

        def frames(sec):
            return int(round(float(sec) * sr / zc)) * zc

        self.block = max(zc, frames(req.get("block_time", 0.18)))
        self.block16 = 320 * self.block // zc
        cross = max(zc, frames(req.get("crossfade", 0.04)))
        self.sola_buf = min(cross, 4 * zc)
        self.sola_search = zc
        self.extra = frames(req.get("extra_ce", 2.5))
        self.extra_r = frames(req.get("extra_right", 0.02))
        self.cd_diff = float(req.get("extra_ce", 2.5)) - float(req.get("extra_dit", 0.5))
        if self.cd_diff < 0:
            raise ValueError("Το αριστερό πλαίσιο πρέπει να είναι μεγαλύτερο από το πλαίσιο DiT.")
        n = self.extra + cross + self.sola_search + self.block + self.extra_r
        self.inp = torch.zeros(n, device=self.dev)
        self.inp16 = torch.zeros(320 * n // zc, device=self.dev)
        self.sola = torch.zeros(self.sola_buf, device=self.dev)
        self.skip_head, self.skip_tail = self.extra // zc, self.extra_r // zc
        self.ret_len = (self.block + self.sola_buf + self.sola_search) // zc
        w = torch.sin(0.5 * np.pi * torch.linspace(0.0, 1.0, self.sola_buf, device=self.dev)) ** 2
        self.fade_in, self.fade_out = w, 1 - w
        self.res2 = None if self.model_sr == sr else tat.Resample(self.model_sr, sr).to(self.dev)
        self.ref_path = req["reference"]
        self.ref, _ = librosa.load(self.ref_path, sr=self.model_sr)
        self.set(req)

    def set(self, req):
        self.steps = int(req.get("steps", getattr(self, "steps", 10)))
        self.cfg = float(req.get("cfg", getattr(self, "cfg", 0.7)))
        self.prompt = float(req.get("max_prompt", getattr(self, "prompt", 3.0)))
        self.threshold = float(req.get("silent_threshold", getattr(self, "threshold", -60)))
        if req.get("reference") and req["reference"] != self.ref_path:
            self.ref_path = req["reference"]
            self.ref, _ = self.librosa.load(self.ref_path, sr=self.model_sr)

    def process(self, x):
        np, torch = self.np, self.torch
        import torch.nn.functional as F

        x = np.asarray(x, dtype=np.float32)
        if x.size != self.block:
            x = np.pad(x, (0, self.block - x.size)) if x.size < self.block else x[: self.block]
        rms = float(np.sqrt(np.mean(x ** 2)) + 1e-9)
        db = 20 * np.log10(rms)
        self.inp[: -self.block] = self.inp[self.block:].clone()
        self.inp[-self.block:] = torch.from_numpy(x).to(self.dev)
        self.inp16[: -self.block16] = self.inp16[self.block16:].clone()
        seg = self.inp[-self.block - 2 * self.zc:].cpu().numpy()
        self.inp16[-320 * (self.block // self.zc + 1):] = torch.from_numpy(
            self.librosa.resample(seg, orig_sr=self.sr, target_sr=16000)[320:]).to(self.dev)
        t0 = time.perf_counter()
        if db < self.threshold:
            y = torch.zeros(self.inp.shape[0] - self.extra, device=self.dev)
        else:
            import contextlib
            import io

            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                y = self.mod.custom_infer(self.ms, self.ref, self.ref_path, self.inp16, self.block16, self.skip_head,
                                          self.skip_tail, self.ret_len, self.steps, self.cfg, self.prompt, self.cd_diff)
            if self.res2 is not None:
                y = self.res2(y)
        ms = (time.perf_counter() - t0) * 1000
        need = self.block + self.sola_buf + self.sola_search
        if y.shape[0] < need:
            y = F.pad(y, (0, need - y.shape[0]))
        conv = y[None, None, : self.sola_buf + self.sola_search]
        nom = F.conv1d(conv, self.sola[None, None, :])
        den = torch.sqrt(F.conv1d(conv ** 2, torch.ones(1, 1, self.sola_buf, device=self.dev)) + 1e-8)
        off = int(torch.argmax(nom[0, 0] / den[0, 0]).item())
        y = y[off:].clone()
        y[: self.sola_buf] *= self.fade_in
        y[: self.sola_buf] += self.sola * self.fade_out
        self.sola[:] = y[self.block: self.block + self.sola_buf]
        return y[: self.block].float().cpu().numpy(), ms, rms


def rt_start(req, progress):
    global _rt, _w
    import torch

    _w = None                       # ελευθέρωσε τα μεγάλα μοντέλα, το live θέλει τη μνήμη
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    ft = req.get("ft") or [None, None]
    if _rt is not None and _rt.get("ft") != ft[0]:
        _rt = None                  # άλλο (fine-tuned) μοντέλο
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    if _rt is None:
        progress(stage="Φόρτωση Seed-VC live (την πρώτη φορά κατεβαίνει ~1.5 GB)…")
        mod = _rt_module()

        class A:
            fp16 = bool(req.get("fp16", True)) and torch.cuda.is_available()
            checkpoint_path = ft[0]
            config_path = ft[1]

        mod.prompt_condition = None
        _rt = {"mod": mod, "models": mod.load_models(A), "stream": None, "ft": ft[0]}
    _rt["mod"].prompt_condition = None
    _rt["stream"] = _Stream(_rt["mod"], _rt["models"], req)
    s = _rt["stream"]
    t = []
    for _ in range(3):              # ζέσταμα: οι πρώτες κλήσεις στην κάρτα είναι αργές
        z = (s.np.random.randn(s.block).astype("float32") * 0.01)
        _, ms, _ = s.process(z)
        t.append(ms)
    s.sola.zero_()
    return {"block_frame": s.block, "warmup_ms": round(min(t), 1), "samplerate": s.sr,
            "device": str(s.dev), "block_ms": round(s.block * 1000 / s.sr)}


def rt_process(req, progress):
    import base64

    import numpy as np

    s = _rt and _rt["stream"]
    if s is None:
        raise RuntimeError("Το live του Seed-VC δεν έχει ξεκινήσει.")
    x = np.frombuffer(base64.b64decode(req["audio"]), dtype=np.float32)
    y, ms, rms = s.process(x)
    return {"audio": base64.b64encode(np.ascontiguousarray(y, dtype=np.float32).tobytes()).decode(),
            "ms": round(ms, 1), "vol": round(rms, 4)}


def rt_config(req, progress):
    s = _rt and _rt["stream"]
    if s is None:
        raise RuntimeError("Το live του Seed-VC δεν έχει ξεκινήσει.")
    if req.get("reference") and req["reference"] != s.ref_path:
        s.mod.prompt_condition = None
    s.set(req)
    return {"ok": True}


def rt_stop(req, progress):
    global _rt
    if _rt:
        _rt["stream"] = None
    if req.get("unload"):
        _rt = None
    return {"ok": True}


def rt_prepare(req, progress):
    import torch

    mod = _rt_module()

    class A:
        fp16 = torch.cuda.is_available()
        checkpoint_path = None
        config_path = None

    progress(stage="Κατέβασμα μοντέλων Seed-VC live…")
    mod.load_models(A)
    return {"ok": True}


if __name__ == "__main__":
    serve({"prepare": prepare, "convert": convert, "ping": lambda r, p: {"pong": True},
           "rt_start": rt_start, "rt_process": rt_process, "rt_config": rt_config, "rt_stop": rt_stop,
           "rt_prepare": rt_prepare})
