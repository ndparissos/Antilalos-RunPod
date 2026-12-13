"""Fine-tuning του Seed-VC πάνω σε μια φωνή. Το αποτέλεσμα «δένεται» σε ένα δείγμα (references/<δείγμα>/ft/<είδος>)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from . import audio, jobs, library, references, xengines
from .paths import DATASETS

KINDS = {
    "live": {"config": "configs/presets/config_dit_mel_seed_uvit_xlsr_tiny.yml", "label": "Live", "sr": 22050},
    "voice": {"config": "configs/presets/config_dit_mel_seed_uvit_whisper_small_wavenet.yml", "label": "Ομιλία", "sr": 22050},
    "sing": {"config": "configs/presets/config_dit_mel_seed_uvit_whisper_base_f0_44k.yml", "label": "Τραγούδι", "sr": 44100},
}
_NOWIN = {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def ft_paths(ref_dir: Path, kind: str) -> tuple[str, str] | None:
    """(checkpoint, config) του εκπαιδευμένου μοντέλου ενός δείγματος, αν υπάρχει."""
    d = ref_dir / "ft" / kind
    ck = d / "ft_model.pth"
    cfgs = sorted(d.glob("*.yml"))
    if ck.exists() and cfgs:
        return str(ck), str(cfgs[0])
    return None


def info(ref_dir: Path) -> dict:
    out = {}
    for k in KINDS:
        meta = ref_dir / "ft" / k / "antilalos.json"
        if ft_paths(ref_dir, k):
            try:
                out[k] = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                out[k] = {}
    return out


def _slices(ds: Path, dst: Path, jid: str) -> tuple[int, float]:
    """Κόβει τις ηχογραφήσεις σε κομμάτια 2–25″ στις παύσεις (το Seed-VC αγνοεί ό,τι είναι πάνω από 30″)."""
    dst.mkdir(parents=True, exist_ok=True)
    files = [f for f in sorted(ds.rglob("*")) if f.suffix.lower() in library.AUDIO_EXT]
    n, total = 0, 0.0
    for i, f in enumerate(files):
        jobs.check(jid)
        jobs.update(jid, stage=f"Ετοιμασία dataset: {i + 1}/{len(files)}", progress=0.02 + 0.06 * i / max(1, len(files)))
        tmp = dst / "_tmp.wav"
        try:
            audio.to_wav(f, tmp, sr=44100, mono=True)
            y, sr = sf.read(str(tmp), dtype="float32")
        except Exception as e:  # noqa: BLE001
            jobs.log(jid, f"Παράλειψη {f.name}: {e}")
            continue
        finally:
            tmp.unlink(missing_ok=True)
        if y.ndim > 1:
            y = y.mean(axis=1)
        # σημεία κοπής: τα πιο ήσυχα σημεία κάθε ~20″
        win = int(0.05 * sr)
        energy = np.sqrt(np.convolve(y ** 2, np.ones(win) / win, mode="same") + 1e-12)
        a = 0
        while a < len(y):
            if len(y) - a <= 25 * sr:
                b = len(y)
            else:
                lo, hi = a + 12 * sr, min(len(y), a + 25 * sr)
                b = lo + int(np.argmin(energy[lo:hi]))
            piece = y[a:b]
            if len(piece) >= 2 * sr and np.abs(piece).max() > 1e-3:
                peak = np.abs(piece).max()
                sf.write(str(dst / f"{n:05d}.wav"), (piece / peak * 0.9).astype(np.float32), sr)
                n += 1
                total += len(piece) / sr
            a = b
    return n, total


def run_finetune(jid: str, p: dict):
    if not xengines.installed("seedvc"):
        raise RuntimeError("Το Seed-VC δεν είναι εγκατεστημένο. Πήγαινε στις «Μηχανές» και πάτα «Εγκατάσταση».")
    new_ref = p.get("reference") in (None, "", "__new__")
    kinds = [k for k in (p.get("kinds") or ["live"]) if k in KINDS]
    if not kinds:
        raise RuntimeError("Διάλεξε τι θα εκπαιδευτεί: Live, Ομιλία ή Τραγούδι.")
    steps = max(50, int(p.get("steps") or 500))
    batch = max(1, int(p.get("batch_size") or 2))
    save_every = max(50, int(p.get("save_every") or 250))

    ds = DATASETS / library.safe_name(p["dataset"]) if p.get("dataset") else Path(p.get("dataset_path") or "")
    if not ds.is_dir():
        raise RuntimeError("Διάλεξε dataset με ηχογραφήσεις της φωνής.")
    work = xengines.ENGINES_DIR / f"_ft_data_{jid}"
    if work.exists():
        shutil.rmtree(work)
    n, total = _slices(ds, work, jid)
    if n == 0:
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError("Δεν βρέθηκε χρήσιμος ήχος στο dataset (χρειάζονται κομμάτια τουλάχιστον 2″).")
    if new_ref:
        # νέο δείγμα από τα πιο μεγάλα κομμάτια του dataset, έως ~20″
        clips = sorted(work.glob("*.wav"), key=lambda f: -sf.info(str(f)).frames)
        parts, sr, got = [], 44100, 0
        for c in clips:
            y, sr = sf.read(str(c), dtype="float32")
            parts.append(y[: max(0, int(20 * sr) - got)])
            got += len(parts[-1])
            if got >= 20 * sr:
                break
        d = references._unique(p.get("name") or "Δείγμα")
        d.mkdir(parents=True)
        sf.write(str(d / "ref.wav"), np.concatenate(parts), sr)
        (d / "meta.json").write_text(json.dumps({"name": p.get("name") or d.name, "added": time.time(),
                                                 "notes": "Από το dataset του fine-tuning"}, ensure_ascii=False),
                                     encoding="utf-8")
        p["reference"] = d.name
        jobs.log(jid, f"Νέο δείγμα «{d.name}» από το dataset ({got / sr:.0f}″).")
    ref = references.get(p["reference"])
    ref_dir = Path(ref["path"]).parent
    jobs.log(jid, f"Dataset: {n} κομμάτια, {total / 60:.1f} λεπτά.")
    if total < 20:
        jobs.log(jid, "Λίγος ήχος: δουλεύει, αλλά με 1–5 λεπτά το αποτέλεσμα είναι πολύ καλύτερο.")

    xengines.unload_all()
    from .engine import free_memory

    free_memory()
    src = xengines._edir("seedvc") / "src"
    py = str(xengines._py("seedvc"))
    # ίδιοι φάκελοι cache με τον worker, για να μην ξανακατεβαίνουν τα μοντέλα
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8",
               HF_HOME=str(xengines.ENGINES_DIR / ".hf"), XDG_CACHE_HOME=str(xengines.ENGINES_DIR / ".cache"),
               TORCH_HOME=str(xengines.ENGINES_DIR / ".torch"), HF_HUB_DISABLE_TELEMETRY="1")
    env.pop("VIRTUAL_ENV", None)
    for k in ("HF_HOME", "XDG_CACHE_HOME", "TORCH_HOME"):
        Path(env[k]).mkdir(parents=True, exist_ok=True)
    try:
        for ki, kind in enumerate(kinds):
            run_dir = ref_dir / "ft" / kind
            if p.get("fresh") and run_dir.exists():
                shutil.rmtree(run_dir)
            run_dir.mkdir(parents=True, exist_ok=True)
            label = KINDS[kind]["label"]
            cmd = [py, "train.py", "--config", str(src / KINDS[kind]["config"]), "--dataset-dir", str(work),
                   "--run-name", str(run_dir), "--batch-size", str(batch), "--max-steps", str(steps),
                   "--max-epochs", "100000", "--save-every", str(save_every), "--num-workers", "0"]
            if p.get("gpu"):
                cmd += ["--gpu", str(int(p["gpu"]))]
            base = ki / len(kinds)
            jobs.update(jid, stage=f"Seed-VC {label}: φόρτωση (την πρώτη φορά κατεβαίνουν βοηθητικά μοντέλα)…",
                        progress=0.1 + 0.88 * base)
            jobs.log(jid, f"▶ Fine-tuning {label}: {steps} βήματα, batch {batch}")
            proc = subprocess.Popen(cmd, cwd=str(src), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, **_NOWIN)
            jobs.register_proc(jid, proc)
            tail = []
            for line in proc.stdout:
                line = line.rstrip()
                if not line:
                    continue
                m = re.search(r"step (\d+), loss: ([\d.eE+-]+)", line)
                if m:
                    s, loss = int(m.group(1)), float(m.group(2))
                    jobs.update(jid, stage=f"Seed-VC {label}: βήμα {s}/{steps} · loss {loss:.3f}",
                                progress=0.1 + 0.88 * (base + min(1, s / steps) / len(kinds)))
                    jobs.log(jid, line)
                elif "%|" not in line:
                    jobs.log(jid, line)
                    tail.append(line)
                    tail = tail[-30:]
            code = proc.wait()
            if code != 0:
                txt = "\n".join(tail).lower()
                if "out of memory" in txt:
                    raise RuntimeError(f"Δεν φτάνει η μνήμη της κάρτας για το {label}. Βάλε batch 1, ή κάν' το στο RunPod.")
                if "cuda" in txt and ("not available" in txt or "no cuda" in txt or "found no nvidia" in txt):
                    raise RuntimeError("Το fine-tuning του Seed-VC θέλει κάρτα NVIDIA.")
                raise RuntimeError(f"Το fine-tuning ({label}) σταμάτησε με σφάλμα. Δες τις λεπτομέρειες.")
            if not ft_paths(ref_dir, kind):
                raise RuntimeError(f"Το fine-tuning ({label}) δεν έβγαλε μοντέλο.")
            (run_dir / "antilalos.json").write_text(json.dumps({
                "steps": steps, "batch": batch, "minutes": round(total / 60, 1), "clips": n,
                "dataset": p.get("dataset") or p.get("dataset_path"), "time": time.time()}, ensure_ascii=False),
                encoding="utf-8")
            for old in run_dir.glob("DiT_epoch_*.pth"):   # τα checkpoints για συνέχιση είναι μεγάλα
                if not p.get("keep_checkpoints"):
                    old.unlink()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    jobs.update(jid, result={"reference": ref["id"], "kinds": kinds})


def delete(rid: str, kind: str):
    ref = references.get(rid)
    d = Path(ref["path"]).parent / "ft" / kind
    if kind not in KINDS or not d.is_dir():
        raise library.LibraryError("Δεν βρέθηκε.")
    shutil.rmtree(d)
