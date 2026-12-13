"""Worker για το SoulX-Singer-SVC (μετατροπή τραγουδιού). Τρέχει μέσα στον φάκελο του SoulX-Singer."""

import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())

import soundfile as sf  # noqa: E402
from worker_base import serve  # noqa: E402

PRE = os.path.join(os.getcwd(), "pretrained_models")
_m = None


def download():
    from huggingface_hub import snapshot_download

    snapshot_download(repo_id="Soul-AILab/SoulX-Singer", local_dir=os.path.join(PRE, "SoulX-Singer"),
                      allow_patterns=["model-svc.pt", "*.yaml", "*.json"])
    snapshot_download(repo_id="Soul-AILab/SoulX-Singer-Preprocess", local_dir=os.path.join(PRE, "SoulX-Singer-Preprocess"),
                      allow_patterns=["rmvpe/*"])
    # το whisper-base που χρειάζεται ο encoder
    from transformers import WhisperFeatureExtractor, WhisperModel

    WhisperFeatureExtractor.from_pretrained("openai/whisper-base")
    WhisperModel.from_pretrained("openai/whisper-base")


def _f0_module():
    # φόρτωση μόνο του αρχείου f0 (το preprocess/tools/__init__ φέρνει βαριά πακέτα που δεν χρειαζόμαστε)
    path = os.path.join(os.getcwd(), "preprocess", "tools", "f0_extraction.py")
    spec = importlib.util.spec_from_file_location("soulx_f0", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def model():
    global _m
    if _m is None:
        import torch
        from cli.inference_svc import build_model
        from soulxsinger.utils.file_utils import load_config

        download()
        print("Φόρτωση SoulX-Singer-SVC…", flush=True)
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        cfg = load_config("soulxsinger/config/soulxsinger.yaml")
        net = build_model(os.path.join(PRE, "SoulX-Singer", "model-svc.pt"), cfg, device=dev, use_fp16=dev == "cuda")
        f0 = _f0_module().F0Extractor(os.path.join(PRE, "SoulX-Singer-Preprocess", "rmvpe", "rmvpe.pt"), device=dev,
                                      target_sr=cfg.audio.sample_rate, max_duration=1200, verbose=False)
        _m = (net, f0, cfg, dev)
    return _m


def prepare(req, progress):
    progress(stage="Κατέβασμα μοντέλων SoulX-Singer (~2 GB)…")
    model()
    return {"ok": True}


def convert(req, progress):
    import torch
    from soulxsinger.utils.audio_utils import load_wav

    net, f0x, cfg, dev = model()
    sr = cfg.audio.sample_rate
    progress(stage="SoulX: pitch δείγματος και πηγής…")
    pt_f0 = torch.from_numpy(f0x.process(req["reference"])).unsqueeze(0).to(dev)
    gt_f0 = torch.from_numpy(f0x.process(req["source"])).unsqueeze(0).to(dev)
    pt_wav = load_wav(req["reference"], sr).to(dev)
    gt_wav = load_wav(req["source"], sr).to(dev)
    pitch = int(req.get("pitch", 0))
    progress(stage="SoulX: μετατροπή τραγουδιού…")
    with torch.no_grad():
        audio, shift = net.infer(pt_wav=pt_wav, gt_wav=gt_wav, pt_f0=pt_f0, gt_f0=gt_f0,
                                 auto_shift=bool(req.get("auto_pitch", True)) and pitch == 0, pitch_shift=pitch,
                                 n_steps=int(req.get("steps", 32)), cfg=float(req.get("cfg", 3.0)),
                                 use_fp16=dev == "cuda")
    sf.write(req["output"], audio.squeeze().float().cpu().numpy(), sr)
    return {"sr": sr, "pitch": int(shift)}


if __name__ == "__main__":
    serve({"prepare": prepare, "convert": convert, "ping": lambda r, p: {"pong": True}})
