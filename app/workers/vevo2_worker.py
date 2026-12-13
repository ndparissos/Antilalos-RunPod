"""Worker για το Vevo2 (Amphion). Τρέχει μέσα στον φάκελο του Amphion.

Δύο λειτουργίες:
- «χροιά» (FM): αλλάζει μόνο τη φωνή, κρατά ύφος, ρυθμό και προφορά του αρχικού. Γρήγορο, χωράει σε 8 GB.
- «πλήρες» (AR + FM): το γλωσσικό μοντέλο (Qwen2.5-0.5B) ξαναγράφει και τον τρόπο ομιλίας με βάση το δείγμα,
  άρα παίρνει και ύφος/προφορά από αυτό. Θέλει τα λόγια (τα βγάζει μόνο του με Whisper), είναι πιο αργό
  και θέλει περισσότερη VRAM (12 GB+ προτείνεται)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402
from worker_base import join, serve, split_points, vram_gb  # noqa: E402

CKPT = os.environ.get("ANTILALOS_VEVO2_CKPT", os.path.join(os.getcwd(), "ckpts", "Vevo2"))
PATTERNS = ["tokenizer/contentstyle_fvq16384_12.5hz/*", "acoustic_modeling/fm_emilia101k_singnet7k_repa/*", "vocoder/*"]
PATTERNS_FULL = PATTERNS + ["tokenizer/prosody_fvq512_6.25hz/*", "contentstyle_modeling/posttrained/*"]
_p = None
_full = False
_texts: dict = {}


def download(full=False):
    from huggingface_hub import snapshot_download

    return snapshot_download(repo_id="RMSnow/Vevo2", repo_type="model", local_dir=CKPT,
                             allow_patterns=PATTERNS_FULL if full else PATTERNS)


def pipeline(full=False, progress=None):
    global _p, _full
    if _p is not None and full and not _full:
        _p = None                                   # ξαναφόρτωση με το γλωσσικό μοντέλο
        import gc

        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    if _p is None:
        import torch
        from models.svc.vevo2.vevo2_utils import Vevo2InferencePipeline

        if full and progress:
            progress(stage="Vevo2 πλήρες: κατέβασμα γλωσσικού μοντέλου (~1.5 GB, μόνο την πρώτη φορά)…")
        d = download(full)
        print("Φόρτωση Vevo2" + (" (πλήρες)…" if full else "…"), flush=True)
        extra = {}
        if full:
            extra = dict(prosody_tokenizer_ckpt_path=os.path.join(d, "tokenizer/prosody_fvq512_6.25hz"),
                         ar_cfg_path=os.path.join(d, "contentstyle_modeling/posttrained/amphion_config.json"),
                         ar_ckpt_path=os.path.join(d, "contentstyle_modeling/posttrained"))
        _p = Vevo2InferencePipeline(
            content_style_tokenizer_ckpt_path=os.path.join(d, "tokenizer/contentstyle_fvq16384_12.5hz"),
            fmt_cfg_path=os.path.join(d, "acoustic_modeling/fm_emilia101k_singnet7k_repa/config.json"),
            fmt_ckpt_path=os.path.join(d, "acoustic_modeling/fm_emilia101k_singnet7k_repa"),
            vocoder_cfg_path=os.path.join(d, "vocoder/config.json"),
            vocoder_ckpt_path=os.path.join(d, "vocoder"),
            device=torch.device("cuda" if torch.cuda.is_available() else "cpu"),
            **extra,
        )
        _full = full
    return _p


def transcribe(p, path: str, language: str | None = None) -> str:
    """Τα λόγια ενός αρχείου, με το Whisper που έχει ήδη φορτωμένο το Vevo2."""
    key = (path, os.path.getmtime(path), language)
    if key not in _texts:
        import torch

        r = p.whisper_model.transcribe(path, language=language or None, fp16=torch.cuda.is_available(),
                                       condition_on_previous_text=False)
        _texts[key] = (r.get("text") or "").strip()
    return _texts[key]


def prepare(req, progress):
    progress(stage="Κατέβασμα μοντέλων Vevo2 (~3 GB)…")
    pipeline()
    return {"ok": True}


def convert(req, progress):
    import librosa

    p = pipeline(req.get("mode") == "full", progress)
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

    if req.get("mode") == "full":
        return _convert_full(req, progress, p, ref_sec, steps)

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


def _convert_full(req, progress, p, ref_sec, steps):
    """Πλήρες Vevo2: λόγια (Whisper) + γλωσσικό μοντέλο για ύφος/προφορά + flow matching για τη φωνή."""
    import librosa

    src, ref, out = req["source"], req["reference"], req["output"]
    work = os.path.dirname(out)
    keep = bool(req.get("keep_prosody", True))     # κράτα μελωδία/τονισμό του αρχικού
    lang = req.get("language") or None
    # το δείγμα κόβεται στο «πόσο από το δείγμα»: μπαίνει και στο prompt του γλωσσικού μοντέλου
    r, rsr = librosa.load(ref, sr=24000, mono=True)
    r = r[: int(ref_sec * rsr)]
    ref_cut = os.path.join(work, "_vevo2_ref.wav")
    sf.write(ref_cut, r, rsr)
    progress(stage="Vevo2 πλήρες: λόγια του δείγματος…")
    ref_text = transcribe(p, ref_cut, lang)
    print(f"Δείγμα: {ref_text}", flush=True)

    y, sr = librosa.load(src, sr=24000, mono=True)
    # το γλωσσικό μοντέλο βγάζει έως ~40″ ανά κλήση: κομμάτια έως 15″
    parts = split_points(y, sr, max_sec=float(req.get("chunk_seconds_full", 15)))
    outs = []
    for i, (a, b) in enumerate(parts):
        progress(stage=f"Vevo2 πλήρες: κομμάτι {i + 1}/{len(parts)}", fraction=i / len(parts))
        if np.abs(y[a:b]).max() < 1e-4:
            outs.append(np.zeros(b - a, dtype=np.float32))
            continue
        piece = os.path.join(work, f"_vevo2_in_{i}.wav")
        sf.write(piece, y[a:b], sr)
        text = transcribe(p, piece, lang)
        print(f"Κομμάτι {i + 1}: {text}", flush=True)
        if not text:                               # χωρίς λόγια (π.χ. μόνο μελωδία): μόνο χροιά
            gen = p.inference_fm(src_wav_path=piece, timbre_ref_wav_path=ref_cut, use_pitch_shift=steps != 0,
                                 used_duration_of_timbre_ref_wav_path=ref_sec,
                                 flow_matching_steps=int(req.get("steps", 32)))
        else:
            gen = p.inference_ar_and_fm(
                target_text=text,
                prosody_wav_path=piece if keep else None,
                style_ref_wav_path=ref_cut,
                style_ref_wav_text=ref_text,
                timbre_ref_wav_path=ref_cut,
                use_prosody_code=keep,
                use_pitch_shift=keep and steps != 0,
                prosody_wav_shifted_steps=steps,
                top_k=int(req.get("top_k", 25)), top_p=float(req.get("top_p", 0.8)),
                temperature=float(req.get("temperature", 1.0)),
                used_duration_of_timbre_ref_wav_path=ref_sec,
                flow_matching_steps=int(req.get("steps", 32)),
            )
        outs.append(gen.squeeze().float().cpu().numpy())
        os.remove(piece)
    os.remove(ref_cut)
    sf.write(out, join(outs, 24000), 24000)
    return {"sr": 24000, "pitch": steps, "mode": "full"}


def prepare_full(req, progress):
    progress(stage="Κατέβασμα του πλήρους Vevo2 (γλωσσικό μοντέλο, ~1.5 GB)…")
    download(True)
    return {"ok": True}


if __name__ == "__main__":
    serve({"prepare": prepare, "prepare_full": prepare_full, "convert": convert, "ping": lambda r, p: {"pong": True}})
