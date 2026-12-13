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
from .paths import DATASETS, EMBEDDERS, ENGINE, MODELS, PRETRAINED, TRAINING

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
            "weights": [{"name": w.name, "epoch": int(m.group(1)) if (m := re.search(r"_(\d+)e_\d+s\.pth$", w.name)) else 0,
                         "mb": round(w.stat().st_size / 1e6, 1)} for w in weights],
            "has_curves": any(d.glob("events.out.tfevents.*")) or any(d.glob("eval/events.out.tfevents.*")),
            "settings": saved_settings(d.name),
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


def _run(jid: str, cmd: list[str], stage: str, on_line=None, env_extra: dict | None = None):
    jobs.update(jid, stage=stage)
    jobs.log(jid, f"▶ {stage}")
    env = dict(os.environ, PYTHONUNBUFFERED="1", **(env_extra or {}))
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


# ----------------------------------------------------------------- ρυθμίσεις
DEFAULTS = {
    # dataset / προεπεξεργασία
    "sample_rate": 40000, "cut": "Automatic", "chunk_len": 3.0, "overlap_len": 0.3, "normalization": "post",
    "noise_filter": False, "cpu_cores": 0,
    # χαρακτηριστικά
    "f0_method": "rmvpe", "embedder_model": "contentvec", "include_mutes": 2, "gpu": "0",
    # εκπαίδευση
    "epochs": 300, "batch_size": 8, "save_every": 10, "save_only_latest": True, "save_every_weights": True,
    "cache_gpu": False, "checkpointing": False, "cleanup": False, "vocoder": "HiFi-GAN",
    "pretrained": "default", "pretrained_custom": "", "overtrain_epochs": 0, "precision": "",
    # προχωρημένα (hyperparameters)
    "learning_rate": None, "lr_decay": None, "c_mel": None, "c_kl": None, "seed": None, "log_interval": None,
    "g_lr_coeff": None, "d_lr_coeff": None, "d_step_per_g_step": None, "multiscale_mel_loss": None,
    "bf16_adamw": None, "randomized": None,
    # index
    "index_algorithm": "Auto",
}
RATES = {"HiFi-GAN": (32000, 40000, 48000), "RefineGAN": (24000, 32000)}
EXTRA_KEYS = ("learning_rate", "lr_decay", "c_mel", "c_kl", "seed", "log_interval", "g_lr_coeff", "d_lr_coeff",
              "d_step_per_g_step", "multiscale_mel_loss", "bf16_adamw", "randomized", "precision", "overtrain_epochs")


def _settings_path(exp: Path) -> Path:
    return exp / "antilalos_train.json"


def saved_settings(name: str) -> dict:
    try:
        return json.loads(_settings_path(TRAINING / library.safe_name(name)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _pretrained_paths(p: dict, sr: int, vocoder: str) -> tuple[str, str]:
    mode = p.get("pretrained", "default")
    if mode is True:
        mode = "default"
    if mode in (False, "none", ""):
        return "", ""
    if mode == "custom":
        d = PRETRAINED / library.safe_name(p.get("pretrained_custom") or "")
        g, dd = d / "G.pth", d / "D.pth"
        if not (g.exists() and dd.exists()):
            raise RuntimeError("Δεν βρέθηκαν τα δικά σου pretrained (G.pth και D.pth). Πρόσθεσέ τα στο «Pretrained».")
        meta = pretrained_info(d.name)
        if meta.get("sample_rate") and int(meta["sample_rate"]) != sr:
            raise RuntimeError(f"Τα pretrained «{d.name}» είναι για {int(meta['sample_rate']) // 1000}k, "
                               f"ενώ η εκπαίδευση είναι {sr // 1000}k. Διάλεξε ίδιο sample rate.")
        return str(g), str(dd)
    from rvc.lib.tools.prerequisites_download import ensure_pretrained

    return ensure_pretrained(vocoder, sr)


def run_train(jid: str, p: dict):
    p = {**DEFAULTS, **{k: v for k, v in p.items() if v is not None}}
    name = library.safe_name(p["name"])
    exp = TRAINING / name
    sr = int(p["sample_rate"])
    vocoder = p["vocoder"]
    if sr not in RATES.get(vocoder, ()):
        raise RuntimeError(f"Ο vocoder {vocoder} δουλεύει μόνο με {', '.join(f'{r // 1000}k' for r in RATES[vocoder])}.")
    cores = int(p.get("cpu_cores") or 0) or max(1, (os.cpu_count() or 2) - 1)
    gpu = str(p.get("gpu") or "0").replace(",", "-").replace(" ", "")
    total = int(p["epochs"])
    steps = p.get("steps") or ["preprocess", "extract", "train", "index", "publish"]
    from . import engine as _eng, xengines

    xengines.unload_all()          # η εκπαίδευση θέλει όλη την κάρτα

    if p.get("fresh") and exp.exists() and "preprocess" in steps:
        shutil.rmtree(exp, ignore_errors=True)
    exp.mkdir(parents=True, exist_ok=True)
    keep = {k: p.get(k) for k in DEFAULTS} | {"dataset": p.get("dataset"), "dataset_path": p.get("dataset_path")}
    _settings_path(exp).write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    n_steps = len([s_ for s_ in steps if s_ != "publish"])
    k = [0]

    def label(txt):
        k[0] += 1
        return f"{k[0]}/{n_steps} {txt}"

    if "preprocess" in steps:
        ds = DATASETS / library.safe_name(p["dataset"]) if p.get("dataset") else Path(p.get("dataset_path") or "")
        if not ds.is_dir() or not any(f.suffix.lower() in library.AUDIO_EXT for f in ds.rglob("*")):
            raise RuntimeError("Το dataset είναι άδειο. Ανέβασε αρχεία ήχου με τη φωνή.")
        jobs.update(jid, progress=0.02)
        _run(jid, [PY, ENGINE / "rvc/train/preprocess/preprocess.py", exp, ds, sr, cores, p["cut"],
                   bool(p["noise_filter"]), float(p["chunk_len"]), float(p["overlap_len"]), p["normalization"]],
             label("Προεπεξεργασία dataset"))

    if "extract" in steps:
        jobs.update(jid, progress=0.08)
        emb, emb_custom = _eng.embedder_args(p["embedder_model"])
        _run(jid, [PY, ENGINE / "rvc/train/extract/extract.py", exp, p["f0_method"], cores, gpu, sr, emb,
                   emb_custom or "None", int(p["include_mutes"])], label("Εξαγωγή pitch και χαρακτηριστικών"))

    if "train" in steps:
        jobs.update(jid, progress=0.15, stage="Pretrained (την πρώτη φορά κατεβαίνουν)…")
        pg, pd = _pretrained_paths(p, sr, vocoder)
        extra = {k_: p[k_] for k_ in EXTRA_KEYS if p.get(k_) not in (None, "")}
        st = label(f"Εκπαίδευση ({total} epochs)")
        stopped = {"over": None}

        def on_line(line):
            m = re.search(r"epoch=(\d+)", line)
            if m:
                e = int(m.group(1))
                jobs.update(jid, progress=0.15 + 0.8 * min(1, e / total), stage=f"{st.split(' ')[0]} Εκπαίδευση · epoch {e}/{total}",
                            epoch=e)
            if "Overtraining detected" in line:
                stopped["over"] = line

        env_extra = {"ANTILALOS_TRAIN_EXTRA": json.dumps(extra)}
        _run(jid, [PY, ENGINE / "rvc/train/train.py", name, int(p["save_every"]), total, pg, pd, gpu,
                   int(p["batch_size"]), sr, bool(p["save_only_latest"]), bool(p["save_every_weights"]),
                   bool(p["cache_gpu"]), bool(p["cleanup"]), vocoder, bool(p["checkpointing"])],
             st, on_line, env_extra)
        if stopped["over"]:
            jobs.log(jid, "Σταμάτησε νωρίτερα: δεν βελτιωνόταν άλλο (ανίχνευση υπερεκπαίδευσης).")

    if "index" in steps:
        jobs.update(jid, progress=0.96)
        for old in exp.glob("*.index"):
            old.unlink()
        _run(jid, [PY, ENGINE / "rvc/train/process/extract_index.py", exp, p["index_algorithm"]], label("Δημιουργία index"))

    if "publish" in steps:
        publish(name)
        jobs.update(jid, result={"model": name})


# ----------------------------------------------------------------- καμπύλες και δείγματα
_tb_cache: dict = {}
CURVES = ("loss/g/total", "loss/g/mel", "loss/g/kl", "loss/g/fm", "loss/g/adv", "loss/d/adv", "learning_rate")


def _events(name: str):
    exp = TRAINING / library.safe_name(name)
    if (exp / "eval").is_dir() and any((exp / "eval").glob("events.out.tfevents.*")):
        exp = exp / "eval"
    files = sorted(exp.glob("events.out.tfevents.*"))
    if not files:
        return None
    sig = tuple((f.name, f.stat().st_size) for f in files)
    hit = _tb_cache.get(name)
    if hit and hit[0] == sig:
        return hit[1]
    from tensorboard.backend.event_processing.event_accumulator import EventAccumulator

    acc = EventAccumulator(str(exp), size_guidance={"scalars": 0, "audio": 0, "images": 1, "tensors": 0})
    acc.Reload()
    _tb_cache[name] = (sig, acc)
    return acc


def curves(name: str, points: int = 300) -> dict:
    acc = _events(name)
    out = {"curves": {}, "samples": [], "info": {}}
    if acc is None:
        return out
    tags = acc.Tags()
    for t in CURVES:
        if t not in tags.get("scalars", []):
            continue
        ev = acc.Scalars(t)
        step = max(1, len(ev) // points)
        out["curves"][t] = [[e.step, round(float(e.value), 5)] for e in ev[::step]]
    for t in tags.get("audio", []):
        for a in acc.Audio(t):
            out["samples"].append({"tag": t, "step": a.step})
    out["samples"].sort(key=lambda x: x["step"])
    info = {}
    try:
        info = json.loads((TRAINING / library.safe_name(name) / "training_data.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    out["info"] = info
    return out


def sample_wav(name: str, step: int) -> bytes:
    acc = _events(name)
    if acc is None:
        raise library.LibraryError("Δεν υπάρχουν δείγματα.")
    for t in acc.Tags().get("audio", []):
        for a in acc.Audio(t):
            if a.step == step:
                return a.encoded_audio_string
    raise library.LibraryError("Δεν βρέθηκε το δείγμα.")


# ----------------------------------------------------------------- δικά σου pretrained
def pretrained_info(pid: str) -> dict:
    d = PRETRAINED / library.safe_name(pid)
    meta = {}
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {"id": d.name, "name": meta.get("name", d.name), "sample_rate": meta.get("sample_rate"),
            "vocoder": meta.get("vocoder", "HiFi-GAN"), "ready": (d / "G.pth").exists() and (d / "D.pth").exists(),
            "size_mb": round(sum(f.stat().st_size for f in d.glob("*.pth")) / 1e6) if d.is_dir() else 0}


def pretrained_list() -> list[dict]:
    return [pretrained_info(d.name) for d in sorted(PRETRAINED.iterdir()) if d.is_dir()]


def _sniff_sr(path: Path) -> int | None:
    try:
        import torch

        ck = torch.load(str(path), map_location="cpu", weights_only=False)
        if isinstance(ck, dict):
            for k in ("sr", "sample_rate"):
                v = ck.get(k)
                if isinstance(v, (int, str)) and str(v).rstrip("k").isdigit():
                    v = int(str(v).rstrip("k"))
                    return v * 1000 if v < 1000 else v
    except Exception:  # noqa: BLE001
        pass
    return None


def run_add_pretrained(jid: str, p: dict):
    from . import tasks

    name = library.safe_name(p.get("name") or "pretrained")
    d = PRETRAINED / name
    d.mkdir(parents=True, exist_ok=True)
    for kind in ("G", "D"):
        dst = d / f"{kind}.pth"
        if p.get(kind.lower()):
            shutil.copy2(tasks.upload_path(p[kind.lower()]), dst)
        elif p.get(f"{kind.lower()}_url"):
            import requests

            url = p[f"{kind.lower()}_url"].strip()
            if "huggingface.co" in url and "/blob/" in url:
                url = url.replace("/blob/", "/resolve/")
            jobs.update(jid, stage=f"Κατέβασμα {kind}…")
            with requests.get(url, stream=True, timeout=60) as r:
                r.raise_for_status()
                with open(dst.with_suffix(".part"), "wb") as f:
                    done = 0
                    for chunk in r.iter_content(1 << 20):
                        jobs.check(jid)
                        f.write(chunk)
                        done += len(chunk)
                        jobs.update(jid, stage=f"Κατέβασμα {kind}: {done >> 20} MB")
            dst.with_suffix(".part").replace(dst)
    finish_pretrained(name, p)
    jobs.update(jid, result={"pretrained": name})


def finish_pretrained(name: str, p: dict) -> dict:
    d = PRETRAINED / library.safe_name(name)
    if not (d / "G.pth").exists() or not (d / "D.pth").exists():
        raise library.LibraryError("Χρειάζονται και τα δύο αρχεία: G (generator) και D (discriminator).")
    sr = int(p.get("sample_rate") or 0) or _sniff_sr(d / "G.pth") or 40000
    (d / "meta.json").write_text(json.dumps({"name": p.get("name") or d.name, "sample_rate": sr,
                                             "vocoder": p.get("vocoder", "HiFi-GAN")}, ensure_ascii=False), encoding="utf-8")
    return pretrained_info(d.name)


def delete_pretrained(pid: str):
    d = (PRETRAINED / library.safe_name(pid)).resolve()
    if d.parent != PRETRAINED.resolve() or not d.is_dir():
        raise library.LibraryError("Δεν βρέθηκε.")
    shutil.rmtree(d)


# ----------------------------------------------------------------- δικοί σου embedders
def embedders_list() -> list[dict]:
    out = []
    for d in sorted(EMBEDDERS.iterdir()):
        if d.is_dir() and (d / "pytorch_model.bin").exists():
            out.append({"id": d.name, "name": d.name, "path": str(d), "ready": (d / "config.json").exists()})
    return out


def add_embedder(name: str, files: list[Path]) -> dict:
    import zipfile

    d = EMBEDDERS / library.safe_name(name)
    d.mkdir(parents=True, exist_ok=True)
    for f in files:
        if f.suffix.lower() == ".zip":
            with zipfile.ZipFile(f) as z:
                for m in z.infolist():
                    base = Path(m.filename).name
                    if base in ("pytorch_model.bin", "config.json", "model.safetensors"):
                        with z.open(m) as src, open(d / base, "wb") as dst:
                            shutil.copyfileobj(src, dst)
        elif f.suffix.lower() == ".json":
            shutil.copy2(f, d / "config.json")
        elif f.suffix.lower() in (".bin", ".pt", ".pth"):
            shutil.copy2(f, d / "pytorch_model.bin")
    if not (d / "pytorch_model.bin").exists() or not (d / "config.json").exists():
        raise library.LibraryError("Ο embedder θέλει δύο αρχεία: pytorch_model.bin και config.json (ή ένα .zip με αυτά).")
    return {"id": d.name, "name": d.name, "path": str(d), "ready": True}


def delete_embedder(eid: str):
    d = (EMBEDDERS / library.safe_name(eid)).resolve()
    if d.parent != EMBEDDERS.resolve() or not d.is_dir():
        raise library.LibraryError("Δεν βρέθηκε.")
    shutil.rmtree(d)


def publish(name: str, weight: str | None = None, as_name: str | None = None) -> dict:
    """Βάζει το τελευταίο (ή το επιλεγμένο) .pth της εκπαίδευσης στη βιβλιοθήκη (ή ως ξεχωριστή φωνή as_name)."""
    exp = TRAINING / library.safe_name(name)
    weights = sorted(exp.glob(f"{exp.name}_*e_*s.pth"), key=lambda p: p.stat().st_mtime)
    if weight:
        weights = [w for w in weights if w.name == Path(weight).name]
    if not weights:
        raise library.LibraryError("Δεν υπάρχει ακόμα έτοιμο .pth από αυτή την εκπαίδευση.")
    w = weights[-1]
    idx = next(iter(_indexes(exp)), None)
    target = library.safe_name(as_name) if as_name else exp.name
    d = MODELS / target
    if d.exists():
        for f in list(d.glob("*.pth")) + list(d.glob("*.index")):
            f.unlink()
    else:
        d.mkdir(parents=True)
    shutil.copy2(w, d / f"{target}.pth")
    if idx:
        shutil.copy2(idx, d / idx.name)
    meta = d / "meta.json"
    m = {}
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    m.update({"name": as_name or exp.name, "source": w.name, "added": m.get("added", time.time())})
    m.pop("_pth", None)
    meta.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    return library.get(target)


def delete_project(name: str):
    exp = (TRAINING / library.safe_name(name)).resolve()
    if exp.parent != TRAINING.resolve() or not exp.is_dir():
        raise library.LibraryError("Δεν βρέθηκε η εκπαίδευση.")
    shutil.rmtree(exp)
