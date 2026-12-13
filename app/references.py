"""Δείγματα φωνής για τις μηχανές zero-shot (Seed-VC, Vevo2, SoulX): data/references/<όνομα>/ref.wav."""

import json
import shutil
import time
from pathlib import Path

import soundfile as sf

from . import audio, jobs, library
from .paths import DATA

REFS = DATA / "references"
REFS.mkdir(parents=True, exist_ok=True)
MAX_SECONDS = 60


def _dir(rid: str) -> Path:
    d = (REFS / rid).resolve()
    if d.parent != REFS.resolve() or not d.is_dir():
        raise library.LibraryError("Δεν βρέθηκε το δείγμα.")
    return d


def get(rid: str) -> dict:
    d = _dir(rid)
    meta = {}
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    wav = d / "ref.wav"
    return {"id": d.name, "name": meta.get("name") or d.name, "path": str(wav), "seconds": round(audio.duration(wav), 1),
            "url": f"/files/references/{d.name}/ref.wav", "added": meta.get("added", 0), "notes": meta.get("notes", ""),
            "isolated": meta.get("isolated", False), "ft": _ft(d)}


def _ft(d: Path) -> dict:
    from .seedvc_ft import info

    return info(d)


def listing() -> list[dict]:
    out = []
    for d in sorted(REFS.iterdir(), key=lambda p: p.name.lower()):
        if d.is_dir() and (d / "ref.wav").exists():
            out.append(get(d.name))
    return out


def _unique(name: str) -> Path:
    base = library.safe_name(name)
    d, i = REFS / base, 2
    while d.exists():
        d, i = REFS / f"{base} ({i})", i + 1
    return d


def run_add(jid: str, p: dict):
    """Νέο δείγμα: μετατροπή σε WAV, κόψιμο, προαιρετικά καθάρισμα από μουσική/reverb."""
    from .engine import separate
    from .settings import load as load_settings
    from .tasks import _pick, upload_name, upload_path

    src = upload_path(p["file"])
    name = p.get("name") or Path(upload_name(p["file"])).stem
    d = _unique(name)
    work = d / "_work"
    work.mkdir(parents=True)
    try:
        jobs.update(jid, stage="Μετατροπή σε WAV…", progress=0.1)
        wav = audio.to_wav(src, work / "in.wav", sr=44100, mono=True)
        start, end = float(p.get("start") or 0), float(p.get("end") or 0)
        data, sr = sf.read(str(wav), dtype="float32")
        a = int(max(0, start) * sr)
        b = int(end * sr) if end and end > start else len(data)
        data = data[a:b][: int(MAX_SECONDS * sr)]
        if len(data) < sr * 3:
            raise RuntimeError("Το δείγμα είναι πολύ μικρό: χρειάζονται τουλάχιστον 3 δευτερόλεπτα (ιδανικά 10–30).")
        sf.write(str(work / "cut.wav"), data, sr)
        cur = work / "cut.wav"
        sets = load_settings()
        if p.get("isolate"):
            jobs.update(jid, stage="Αφαίρεση μουσικής από το δείγμα…", progress=0.3)
            st = separate(cur, work / "sep", sets["separator_model"], log=lambda s: jobs.log(jid, s))
            cur = _pick(st, ("vocals", "vocal")) or cur
        if p.get("dereverb"):
            jobs.update(jid, stage="Αφαίρεση reverb…", progress=0.6)
            st = separate(cur, work / "drv", sets["dereverb_model"], log=lambda s: jobs.log(jid, s))
            cur = _pick(st, ("noreverb", "dry", "no_reverb")) or cur
        audio.to_wav(cur, d / "ref.wav", sr=44100, mono=True)
        (d / "meta.json").write_text(json.dumps({"name": name, "added": time.time(),
                                                 "isolated": bool(p.get("isolate"))}, ensure_ascii=False), encoding="utf-8")
        jobs.add_output(jid, d / "ref.wav", f"Δείγμα «{name}»")
        jobs.update(jid, result={"reference": d.name})
    except Exception:
        shutil.rmtree(d, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


def rename(rid: str, name: str) -> dict:
    d = _dir(rid)
    meta_p = d / "meta.json"
    meta = {}
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    meta["name"] = name
    meta_p.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    if library.safe_name(name) != d.name:
        nd = _unique(name)
        d.rename(nd)
        return get(nd.name)
    return get(d.name)


def delete(rid: str):
    shutil.rmtree(_dir(rid))
