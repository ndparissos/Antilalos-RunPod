"""Worker για το Vevo2 (Amphion): μετατροπή φωνής/τραγουδιού κρατώντας το ύφος (μόνο το μοντέλο flow-matching).
Τρέχει μέσα στον φάκελο του Amphion."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
from worker_base import join, serve, split_points, vram_gb  # noqa: E402

CKPT = os.environ.get("ANTILALOS_VEVO2_CKPT", os.path.join(os.getcwd(), "ckpts", "Vevo2"))
PATTERNS = ["tokenizer/contentstyle_fvq16384_12.5hz/*", "acoustic_modeling/fm_emilia101k_singnet7k_repa/*", "vocoder/*"]
_p = None


def download():
    from huggingface_hub import snapshot_download

    return snapshot_download(repo_id="RMSnow/Vevo2", repo_type="model", local_dir=CKPT, allow_patterns=PATTERNS)


def pipeline():
    global _p
    if _p is None:
        import torch
        from models.svc.vevo2.vevo2_utils import Vevo2InferencePipeline

        d = download()
        print("Φόρτωση Vevo2…", flush=True)
        _p = Vevo2InferencePipeline(
            content_style_tokenizer_ckpt_path=os.path.join(d, "tokenizer/contentstyle_fvq16384_12.5hz"),
            fmt_cfg_path=os.path.join(d, "acoustic_modeling/fm_emilia101k_singnet7k_repa/config.json"),
            fmt_ckpt_path=os.path.join(d, "acoustic_modeling/fm_emilia101k_singnet7k_repa"),
            vocoder_cfg_path=os.path.join(d, "vocoder/config.json"),
            vocoder_ckpt_path=os.path.join(d, "vocoder"),
            device=torch.device("cuda" if torch.cuda.is_available() else "cpu"),
        )
    return _p


def prepare(req, progress):
    progress(stage="Κατέβασμα μοντέλων Vevo2 (~3 GB)…")
    pipeline()
    return {"ok": True}


def convert(req, progress):
    import librosa

    p = pipeline()
    src, ref, out = req["source"], req["reference"], req["output"]
    work = os.path.dirname(out)
    # πόσο από το δείγμα χρησιμοποιείται: πιο πολύ = πιο ίδια φωνή αλλά περισσότερη VRAM
    vram = vram_gb()
    ref_sec = float(req.get("ref_seconds") or (12 if 0 < vram < 10 else 20 if vram < 16 else 30))
    pitch = req.get("pitch")
    if req.get("auto_pitch", True) and not pitch:
        progress(stage="Vevo2: υπολογισμός τόνου…")
        steps = p.get_shifted_steps(src, ref)
    else:
        steps = int(pitch or 0)
    p.get_shifted_steps = lambda *_a, **_k: steps          # ίδιος τόνος σε όλα τα κομμάτια

    y, sr = librosa.load(src, sr=24000, mono=True)
    parts = split_points(y, sr, max_sec=float(req.get("chunk_seconds", 20)))
    outs = []
    for i, (a, b) in enumerate(parts):
        progress(stage=f"Vevo2: κομμάτι {i + 1}/{len(parts)}", fraction=i / len(parts))
        piece = os.path.join(work, f"_vevo2_in_{i}.wav")
        sf.write(piece, y[a:b], sr)
        if np.abs(y[a:b]).max() < 1e-4:
            outs.append(np.zeros(b - a, dtype=np.float32))
            continue
        gen = p.inference_fm(src_wav_path=piece, timbre_ref_wav_path=ref, use_pitch_shift=steps != 0,
                             used_duration_of_timbre_ref_wav_path=ref_sec,
                             flow_matching_steps=int(req.get("steps", 32)))
        outs.append(gen.squeeze().float().cpu().numpy())
        os.remove(piece)
    sf.write(out, join(outs, 24000), 24000)
    return {"sr": 24000, "pitch": steps}


if __name__ == "__main__":
    serve({"prepare": prepare, "convert": convert, "ping": lambda r, p: {"pong": True}})
