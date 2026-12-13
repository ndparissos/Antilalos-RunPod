"""Βοηθητικά ήχου: ffmpeg για αποκωδικοποίηση/κωδικοποίηση, μίξη."""

import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

from .paths import ENGINE

FORMATS = {"WAV": ".wav", "MP3": ".mp3", "FLAC": ".flac", "OGG": ".ogg", "M4A": ".m4a"}
_NOWIN = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def ffmpeg() -> str:
    for cand in (ENGINE / "ffmpeg.exe", ENGINE / "ffmpeg"):
        if cand.exists():
            return str(cand)
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("Λείπει το ffmpeg. Περίμενε να τελειώσει το κατέβασμα των βασικών αρχείων και ξαναδοκίμασε.")
    return found


def run_ffmpeg(args: list[str]):
    r = subprocess.run([ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", **_NOWIN)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + (r.stderr.strip()[-600:] or f"κωδικός {r.returncode}"))


def to_wav(src: Path, dst: Path, sr: int = 44100, mono: bool = False) -> Path:
    """Οποιοδήποτε αρχείο ήχου/βίντεο -> WAV (float)."""
    args = ["-i", str(src), "-vn", "-ar", str(sr), "-c:a", "pcm_f32le"]
    if mono:
        args += ["-ac", "1"]
    run_ffmpeg([*args, str(dst)])
    return dst


def duration(path: Path) -> float:
    try:
        info = sf.info(str(path))
        return info.frames / info.samplerate
    except Exception:  # noqa: BLE001
        return 0.0


def export(src_wav: Path, dst_noext: Path, fmt: str) -> Path:
    fmt = fmt.upper() if fmt.upper() in FORMATS else "WAV"
    dst = dst_noext.with_suffix(FORMATS[fmt])
    if fmt == "WAV":
        data, sr = sf.read(str(src_wav), dtype="float32")
        sf.write(str(dst), data, sr, subtype="PCM_24")
    elif fmt == "FLAC":
        data, sr = sf.read(str(src_wav), dtype="float32")
        sf.write(str(dst), data, sr, subtype="PCM_24")
    else:
        codec = {"MP3": ["-c:a", "libmp3lame", "-b:a", "320k"], "OGG": ["-c:a", "libvorbis", "-q:a", "8"],
                 "M4A": ["-c:a", "aac", "-b:a", "256k"]}[fmt]
        run_ffmpeg(["-i", str(src_wav), *codec, str(dst)])
    return dst


def _load(path: Path, sr: int) -> np.ndarray:
    import librosa

    data, s = sf.read(str(path), dtype="float32", always_2d=True)
    data = data.T  # (ch, n)
    if data.shape[0] == 1:
        data = np.vstack([data, data])
    data = data[:2]
    if s != sr:
        data = librosa.resample(data, orig_sr=s, target_sr=sr, res_type="soxr_hq")
    return data


def mix(tracks: list[tuple[Path, float]], dst: Path, sr: int = 44100) -> Path:
    """Μίξη στερεοφωνικών κομματιών με κέρδος σε dB. Αποφεύγει το clipping."""
    arrs = []
    for p, gain_db in tracks:
        if p and Path(p).exists():
            arrs.append(_load(Path(p), sr) * (10 ** (gain_db / 20)))
    if not arrs:
        raise RuntimeError("Δεν υπάρχουν κομμάτια για μίξη.")
    n = max(a.shape[1] for a in arrs)
    out = np.zeros((2, n), dtype=np.float32)
    for a in arrs:
        out[:, : a.shape[1]] += a
    peak = float(np.abs(out).max() or 1.0)
    if peak > 0.98:
        out *= 0.98 / peak
    sf.write(str(dst), out.T, sr, subtype="FLOAT")
    return dst


def pitch_shift(src: Path, dst: Path, semitones: float) -> Path:
    """Αλλαγή τονικότητας (για το μουσικό κομμάτι, ώστε να ταιριάζει με τη φωνή)."""
    if not semitones:
        shutil.copy2(src, dst)
        return dst
    import librosa

    data, sr = sf.read(str(src), dtype="float32", always_2d=True)
    out = np.vstack([librosa.effects.pitch_shift(data[:, c], sr=sr, n_steps=float(semitones), res_type="soxr_hq")
                     for c in range(data.shape[1])])
    sf.write(str(dst), out.T, sr, subtype="FLOAT")
    return dst
