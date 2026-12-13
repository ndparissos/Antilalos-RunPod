"""Η μηχανή φωνής (Applio): μετατροπή, διαχωρισμός, βασικά αρχεία, πληροφορίες κάρτας."""

import os
import sys
import threading
from pathlib import Path

from . import jobs
from .paths import ENGINE, SEPARATOR_MODELS

_vc = None
_vc_lock = threading.Lock()

F0_METHODS = ["rmvpe", "fcpe", "crepe", "swift"]
EMBEDDERS = ["contentvec", "spin", "spin-v2", "chinese-hubert-base", "japanese-hubert-base", "korean-hubert-base"]

SEPARATORS = {
    "model_bs_roformer_ep_317_sdr_12.9755.ckpt": "BS-Roformer 317 (φωνή + μουσική, προτεινόμενο)",
    "vocals_mel_band_roformer.ckpt": "MelBand Roformer Kim (πιο καθαρή φωνή)",
    "melband_roformer_big_beta4.ckpt": "MelBand Roformer Big Beta 4",
    "mel_band_roformer_instrumental_becruily.ckpt": "MelBand Instrumental (becruily, καλύτερη μουσική)",
    "htdemucs_ft.yaml": "Demucs v4 FT (κλασικό)",
}
KARAOKE = {
    "mel_band_roformer_karaoke_becruily.ckpt": "Karaoke becruily (προτεινόμενο)",
    "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt": "Karaoke aufr33/viperx",
    "bs_roformer_karaoke_frazer_becruily.ckpt": "BS Karaoke frazer/becruily",
}
DEREVERB = {
    "dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt": "De-Reverb anvuew (προτεινόμενο)",
    "dereverb_mel_band_roformer_less_aggressive_anvuew_sdr_18.8050.ckpt": "De-Reverb πιο ήπιο",
    "dereverb-echo_mel_band_roformer_sdr_13.4843_v2.ckpt": "De-Reverb + Echo v2",
}
DENOISE = {
    "denoise_mel_band_roformer_aufr33_sdr_27.9959.ckpt": "Denoise aufr33",
    "denoise_mel_band_roformer_aufr33_aggr_sdr_27.9768.ckpt": "Denoise aufr33 (επιθετικό)",
}


def gpu_info() -> dict:
    import torch

    if torch.cuda.is_available():
        gpus = []
        for i in range(torch.cuda.device_count()):
            p = torch.cuda.get_device_properties(i)
            gpus.append({"name": p.name, "vram_gb": round(p.total_memory / 1024**3, 1)})
        return {"device": "cuda", "gpus": gpus, "torch": torch.__version__, "cuda": torch.version.cuda}
    return {"device": "cpu", "gpus": [], "torch": torch.__version__, "cuda": None}


def vram_gb() -> float:
    try:
        import torch

        if torch.cuda.is_available():
            return torch.cuda.get_device_properties(0).total_memory / 1024**3
    except Exception:  # noqa: BLE001
        pass
    return 0.0


def _need() -> list[Path]:
    m = ENGINE / "rvc" / "models"
    files = [m / "predictors" / "rmvpe.pt", m / "predictors" / "fcpe.pt",
             m / "embedders" / "contentvec" / "pytorch_model.bin", m / "embedders" / "contentvec" / "config.json"]
    if sys.platform == "win32":
        files += [ENGINE / "ffmpeg.exe", ENGINE / "ffprobe.exe"]
    return files


def prerequisites_missing() -> list[str]:
    return [p.name for p in _need() if not (p.is_file() and p.stat().st_size > 0)]


def ensure_prerequisites_job():
    """Κατεβάζει rmvpe, fcpe, contentvec (και ffmpeg στα Windows) αν λείπουν."""
    if not prerequisites_missing():
        return None
    for j in jobs.listing():
        if j["kind"] == "setup" and j["status"] in ("queued", "running"):
            return j

    def run(jid, _p):
        jobs.update(jid, stage="Κατέβασμα βασικών αρχείων (rmvpe, fcpe, contentvec)…")
        from rvc.lib.tools.prerequisites_download import prequisites_download_pipeline

        try:
            prequisites_download_pipeline(False, True, sys.platform == "win32")
        except Exception as e:  # noqa: BLE001
            jobs.log(jid, repr(e))
            raise RuntimeError("Δεν κατέβηκαν από το Hugging Face. Έλεγξε τη σύνδεση στο internet και πάτα «Κατέβασέ τα».") from None
        miss = prerequisites_missing()
        if miss:
            raise RuntimeError("Δεν κατέβηκαν: " + ", ".join(miss) + ". Έλεγξε τη σύνδεση και ξαναδοκίμασε.")

    return jobs.submit("setup", "Βασικά αρχεία μηχανής", run, {}, lane="io")


def converter():
    global _vc
    with _vc_lock:
        if _vc is None:
            from rvc.infer.infer import VoiceConverter

            _vc = VoiceConverter()
        return _vc


def embedder_args(name: str | None) -> tuple[str, str | None]:
    """Όνομα embedder (ή φάκελος δικού σου embedder) -> (embedder_model, embedder_model_custom)."""
    from .paths import EMBEDDERS as EMB_DIR

    name = name or "contentvec"
    if name in EMBEDDERS:
        return name, None
    for cand in (Path(name), EMB_DIR / Path(name).name):
        if cand.is_dir() and (cand / "pytorch_model.bin").exists():
            return "custom", str(cand)
    return "contentvec", None


def convert_file(src: Path, dst_wav: Path, model: dict, o: dict) -> Path:
    """Μετατροπή ενός WAV με φωνή από τη βιβλιοθήκη. Επιστρέφει WAV."""
    vc = converter()
    kw = dict(
        audio_input_path=str(src), audio_output_path=str(dst_wav), model_path=model["pth"],
        index_path=model["index"] if o.get("index_rate", 0) > 0 else "",
        pitch=int(o.get("pitch", 0)), f0_method=o.get("f0_method", "rmvpe"),
        index_rate=float(o.get("index_rate", 0.5)), volume_envelope=float(o.get("volume_envelope", 1.0)),
        protect=float(o.get("protect", 0.33)), f0_autotune=bool(o.get("autotune")),
        f0_autotune_strength=float(o.get("autotune_strength", 1.0)),
        embedder_model=o.get("embedder_model") or model["info"].get("embedder") or "contentvec",
        export_format="WAV", sid=int(o.get("sid", 0)),
        proposed_pitch=bool(o.get("proposed_pitch")), proposed_pitch_threshold=float(o.get("proposed_pitch_threshold", 155)),
        formant_shifting=bool(o.get("formant_shifting")), formant_qfrency=float(o.get("formant_qfrency", 1.0)),
        formant_timbre=float(o.get("formant_timbre", 1.0)),
        cleanup_mode=o.get("cleanup_mode", "off"), cleanup_strength=float(o.get("cleanup_strength", 12)),
    )
    kw["embedder_model"], kw["embedder_model_custom"] = embedder_args(kw["embedder_model"])
    vc.convert_audio(**kw)
    if not dst_wav.exists():
        raise RuntimeError("Η μετατροπή δεν έβγαλε αρχείο. Δες το log για λεπτομέρειες.")
    return dst_wav


_separator = None
_sep_lock = threading.Lock()


def separate(src: Path, out_dir: Path, model_file: str, log=print) -> dict[str, Path]:
    """Διαχωρισμός με audio-separator. Επιστρέφει {stem_lower: path}."""
    global _separator
    from audio_separator.separator import Separator

    out_dir.mkdir(parents=True, exist_ok=True)
    with _sep_lock:
        if _separator is None:
            import logging

            _separator = Separator(log_level=logging.WARNING, model_file_dir=str(SEPARATOR_MODELS),
                                   output_dir=str(out_dir), output_format="WAV")
        _separator.output_dir = str(out_dir)
        if getattr(_separator, "_loaded", None) != model_file:
            log(f"Φόρτωση μοντέλου διαχωρισμού {model_file} (την πρώτη φορά κατεβαίνει)…")
            _separator.load_model(model_filename=model_file)
            _separator._loaded = model_file
        if getattr(_separator, "model_instance", None) is not None:
            _separator.model_instance.output_dir = str(out_dir)
        files = _separator.separate(str(src))
    out = {}
    for f in files:
        p = Path(f)
        if not p.is_absolute():
            p = out_dir / p
        import re

        m = re.search(r"_\(([^)]+)\)", p.stem)
        out[(m.group(1) if m else p.stem).lower()] = p
    return out


def free_memory():
    import gc

    import torch

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
