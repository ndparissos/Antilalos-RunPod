"""Εκπαίδευση νέας φωνής: προεπεξεργασία → εξαγωγή χαρακτηριστικών → εκπαίδευση → index → βιβλιοθήκη."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import audio, jobs, library
from .paths import DATASETS, ENGINE, MODELS, TRAINING

PY = sys.executable
_NOWIN = audio._NOWIN


def _indexes(d: Path) -> list[Path]:
    return sorted((i for i in d.glob("*.index") if not i.name.startswith("trained")),
                  key=lambda p: (not p.name.startswith("added"), p.name))


def projects() -> list[dict]:
    out = []
    for d in sorted(TRAINING.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir() or d.name in ("zips", "mute", "mute_spin", "mute_spin-v2", "reference") or d.name.startswith("."):
            continue
        weights = sorted(d.glob(f"{d.name}_*e_*s.pth"), key=lambda p: p.stat().st_mtime)
        epochs = [int(m.group(1)) for w in weights if (m := re.search(r"_(\d+)e_\d+s\.pth$", w.name))]
        info = {}
        try:
            info = json.loads((d / "model_info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        cfg = {}
        try:
            cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        out.append({
            "name": d.name,
            "preprocessed": (d / "sliced_audios").is_dir(),
            "extracted": (d / "extracted").is_dir() and (d / "filelist.txt").exists(),
            "checkpoint": any(d.glob("G_*.pth")),
            "epochs": max(epochs) if epochs else 0,
            "weights": [w.name for w in weights][-5:],
            "index": next((i.name for i in _indexes(d)), None),
            "sample_rate": cfg.get("data", {}).get("sample_rate") or info.get("sample_rate"),
            "embedder": info.get("embedder_model"),
            "updated": d.stat().st_mtime,
            "in_library": (MODELS / d.name).is_dir(),
        })
    return out


def dataset_dir(name: str) -> Path:
    d = DATASETS / library.safe_name(name)
    d.mkdir(parents=True, exist_ok=True)
    return d


def add_to_dataset(name: str, files: list[Path]) -> dict:
    import zipfile

    d = dataset_dir(name)
    n = 0
    for f in files:
        if f.suffix.lower() == ".zip":
            with zipfile.ZipFile(f) as z:
                for m in z.infolist():
                    if not m.is_dir() and Path(m.filename).suffix.lower() in library.AUDIO_EXT:
                        target = d / library.safe_name(Path(m.filename).name)
                        with z.open(m) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        n += 1
        elif f.suffix.lower() in library.AUDIO_EXT:
            shutil.copy2(f, d / library.safe_name(f.name))
            n += 1
    return dataset_info(name) | {"added": n}


def dataset_info(name: str) -> dict:
    d = DATASETS / library.safe_name(name)
    files = [f for f in d.glob("*") if f.suffix.lower() in library.AUDIO_EXT] if d.is_dir() else []
    secs = sum(audio.duration(f) for f in files if f.suffix.lower() in (".wav", ".flac", ".ogg", ".mp3"))
    return {"name": d.name, "path": str(d), "files": len(files), "seconds": round(secs)}


def datasets() -> list[dict]:
    return [dataset_info(d.name) for d in sorted(DATASETS.iterdir()) if d.is_dir()]


def _run(jid: str, cmd: list[str], stage: str, on_line=None):
    jobs.update(jid, stage=stage)
    jobs.log(jid, f"▶ {stage}")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    p = subprocess.Popen([str(c) for c in cmd], cwd=str(ENGINE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", env=env, bufsize=1, **_NOWIN)
    jobs.register_proc(jid, p)
    last = []
    for line in p.stdout:
        for part in line.replace("\r", "\n").split("\n"):
            part = part.rstrip()
            if not part:
                continue
            if "it/s]" in part or "s/it]" in part:      # γραμμές προόδου tqdm: κράτα μόνο την τελευταία
                last = [part]
                if on_line:
                    on_line(part)
                continue
            jobs.log(jid, part)
            if on_line:
                on_line(part)
    p.wait()
    jobs.check(jid)
    if p.returncode != 0:
        if last:
            jobs.log(jid, last[-1])
        raise RuntimeError(f"Το βήμα «{stage}» απέτυχε (κωδικός {p.returncode}). Δες το log.")


def run_train(jid: str, p: dict):
    name = library.safe_name(p["name"])
    exp = TRAINING / name
    sr = int(p.get("sample_rate", 40000))
    cores = max(1, (os.cpu_count() or 2) - 1)
    gpu = str(p.get("gpu", "0"))
    f0 = p.get("f0_method", "rmvpe")
    emb = p.get("embedder_model", "contentvec")
    total = int(p.get("epochs", 300))
    steps = p.get("steps") or ["preprocess", "extract", "train", "index", "publish"]
    from . import xengines

    xengines.unload_all()          # η εκπαίδευση θέλει όλη την κάρτα

    if p.get("fresh") and exp.exists() and "preprocess" in steps:
        shutil.rmtree(exp, ignore_errors=True)
    exp.mkdir(parents=True, exist_ok=True)

    if "preprocess" in steps:
        ds = DATASETS / library.safe_name(p["dataset"]) if p.get("dataset") else Path(p.get("dataset_path", ""))
        if not ds.is_dir() or not any(f.suffix.lower() in library.AUDIO_EXT for f in ds.iterdir()):
            raise RuntimeError("Το dataset είναι άδειο. Ανέβασε αρχεία ήχου με τη φωνή.")
        jobs.update(jid, progress=0.02)
        _run(jid, [PY, ENGINE / "rvc/train/preprocess/preprocess.py", exp, ds, sr, cores,
                   p.get("cut", "Automatic"), bool(p.get("noise_filter")), float(p.get("chunk_len", 3.0)),
                   float(p.get("overlap_len", 0.3)), p.get("normalization", "post")],
             "1/4 Προεπεξεργασία dataset")

    if "extract" in steps:
        jobs.update(jid, progress=0.08)
        _run(jid, [PY, ENGINE / "rvc/train/extract/extract.py", exp, f0, cores, gpu, sr, emb, "None",
                   int(p.get("include_mutes", 2))], "2/4 Εξαγωγή pitch και χαρακτηριστικών")

    if "train" in steps:
        jobs.update(jid, progress=0.15, stage="Κατέβασμα pretrained (μόνο την πρώτη φορά)…")
        vocoder = p.get("vocoder", "HiFi-GAN")
        pg = pd = ""
        if p.get("pretrained", True):
            from rvc.lib.tools.prerequisites_download import ensure_pretrained

            pg, pd = ensure_pretrained(vocoder, sr)
        start_epoch = [0]

        def on_line(line):
            m = re.search(r"epoch=(\d+)", line)
            if m:
                e = int(m.group(1))
                if not start_epoch[0]:
                    start_epoch[0] = e
                jobs.update(jid, progress=0.15 + 0.8 * min(1, e / total), stage=f"3/4 Εκπαίδευση · epoch {e}/{total}",
                            epoch=e)

        _run(jid, [PY, ENGINE / "rvc/train/train.py", name, int(p.get("save_every", 10)), total, pg, pd, gpu,
                   int(p.get("batch_size", 8)), sr, bool(p.get("save_only_latest", True)), True,
                   bool(p.get("cache_gpu", False)), False, vocoder, bool(p.get("checkpointing", False))],
             f"3/4 Εκπαίδευση ({total} epochs)", on_line)

    if "index" in steps:
        jobs.update(jid, progress=0.96)
        for old in exp.glob("*.index"):
            old.unlink()
        _run(jid, [PY, ENGINE / "rvc/train/process/extract_index.py", exp, p.get("index_algorithm", "Auto")],
             "4/4 Δημιουργία index")

    if "publish" in steps:
        publish(name)
        jobs.update(jid, result={"model": name})


def publish(name: str, weight: str | None = None) -> dict:
    """Βάζει το τελευταίο (ή το επιλεγμένο) .pth της εκπαίδευσης στη βιβλιοθήκη."""
    exp = TRAINING / library.safe_name(name)
    weights = sorted(exp.glob(f"{exp.name}_*e_*s.pth"), key=lambda p: p.stat().st_mtime)
    if weight:
        weights = [w for w in weights if w.name == Path(weight).name]
    if not weights:
        raise library.LibraryError("Δεν υπάρχει ακόμα έτοιμο .pth από αυτή την εκπαίδευση.")
    w = weights[-1]
    idx = next(iter(_indexes(exp)), None)
    d = MODELS / exp.name
    if d.exists():
        for f in list(d.glob("*.pth")) + list(d.glob("*.index")):
            f.unlink()
    else:
        d.mkdir(parents=True)
    shutil.copy2(w, d / f"{exp.name}.pth")
    if idx:
        shutil.copy2(idx, d / idx.name)
    meta = d / "meta.json"
    m = {}
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    m.update({"name": exp.name, "source": w.name, "added": m.get("added", time.time())})
    m.pop("_pth", None)
    meta.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    return library.get(exp.name)


def delete_project(name: str):
    exp = (TRAINING / library.safe_name(name)).resolve()
    if exp.parent != TRAINING.resolve() or not exp.is_dir():
        raise library.LibraryError("Δεν βρέθηκε η εκπαίδευση.")
    shutil.rmtree(exp)
