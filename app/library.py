"""Βιβλιοθήκη φωνών: models/<όνομα>/{<όνομα>.pth, *.index, meta.json}."""

import json
import re
import shutil
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path

from .paths import MODELS

AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".wma", ".webm", ".mp4", ".mkv", ".mov"}


class LibraryError(Exception):
    pass


def safe_name(name: str) -> str:
    name = unicodedata.normalize("NFC", str(name)).strip()
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:80] or "voice"


def _unique_dir(name: str) -> Path:
    base = safe_name(name)
    d, i = MODELS / base, 2
    while d.exists():
        d, i = MODELS / f"{base} ({i})", i + 1
    return d


def read_pth_info(pth: Path) -> dict:
    """Διαβάζει τα στοιχεία ενός .pth. Πετάει LibraryError αν δεν είναι μοντέλο φωνής RVC."""
    import torch

    try:
        cpt = torch.load(str(pth), map_location="cpu", weights_only=True)
    except Exception as e:  # noqa: BLE001
        raise LibraryError(f"Το {pth.name} δεν διαβάζεται ως μοντέλο ({e.__class__.__name__}).") from e
    if not isinstance(cpt, dict):
        raise LibraryError(f"Το {pth.name} δεν είναι μοντέλο RVC.")
    if "weight" not in cpt or "config" not in cpt:
        if "model" in cpt and "optimizer" in cpt:
            raise LibraryError(f"Το {pth.name} είναι checkpoint εκπαίδευσης (G_/D_), όχι μοντέλο φωνής. "
                               "Χρησιμοποίησε το μικρό .pth (π.χ. όνομα_200e_4000s.pth ή από το assets/weights).")
        raise LibraryError(f"Το {pth.name} δεν είναι μοντέλο φωνής RVC.")
    cfg = cpt["config"]
    sr = cfg[-1] if isinstance(cfg, (list, tuple)) and cfg else None
    w = cpt["weight"]
    speakers = None
    try:
        speakers = int(w["emb_g.weight"].shape[0])
    except Exception:  # noqa: BLE001
        pass
    info = {
        "sample_rate": int(sr) if isinstance(sr, (int, float)) else None,
        "version": cpt.get("version", "v1"),
        "f0": bool(cpt.get("f0", 1)),
        "epoch": cpt.get("epoch") or cpt.get("info"),
        "step": cpt.get("step"),
        "embedder": cpt.get("embedder_model") or "contentvec",
        "vocoder": cpt.get("vocoder", "HiFi-GAN"),
        "author": cpt.get("author"),
        "created": cpt.get("creation_date"),
        "speakers": speakers,
        "size": pth.stat().st_size,
    }
    if isinstance(info["epoch"], str):
        m = re.search(r"(\d+)", info["epoch"])
        info["epoch"] = int(m.group(1)) if m else None
    return info


def _meta_path(d: Path) -> Path:
    return d / "meta.json"


def _read_meta(d: Path) -> dict:
    try:
        return json.loads(_meta_path(d).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(d: Path, meta: dict):
    _meta_path(d).write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def _files(d: Path):
    pths = sorted(p for p in d.glob("*.pth") if p.is_file())
    idx = sorted(d.glob("*.index"), key=lambda p: (not p.name.startswith("added"), p.name))
    return (pths[0] if pths else None), (idx[0] if idx else None)


def get(mid: str) -> dict:
    d = (MODELS / mid).resolve()
    if d.parent != MODELS.resolve() or not d.is_dir():
        raise LibraryError("Δεν βρέθηκε η φωνή.")
    pth, index = _files(d)
    if not pth:
        raise LibraryError(f"Η φωνή «{mid}» δεν έχει αρχείο .pth.")
    meta = _read_meta(d)
    st = pth.stat()
    if meta.get("_pth") != [pth.name, st.st_size, st.st_mtime]:
        try:
            meta["info"] = read_pth_info(pth)
        except LibraryError as e:
            meta["info"] = {"error": str(e)}
        meta["_pth"] = [pth.name, st.st_size, st.st_mtime]
        meta.setdefault("added", time.time())
        _write_meta(d, meta)
    return {"id": d.name, "name": meta.get("name") or d.name, "pth": str(pth), "index": str(index) if index else "",
            "pth_name": pth.name, "index_name": index.name if index else None, "info": meta.get("info", {}),
            "favorite": bool(meta.get("favorite")), "notes": meta.get("notes", ""), "added": meta.get("added", 0),
            "pitch": meta.get("pitch", 0)}


def listing() -> list[dict]:
    out = []
    for d in sorted(MODELS.iterdir(), key=lambda p: p.name.lower()):
        if d.is_dir():
            try:
                out.append(get(d.name))
            except LibraryError:
                continue
    return out


def update(mid: str, **kw) -> dict:
    m = get(mid)
    d = MODELS / m["id"]
    meta = _read_meta(d)
    for k in ("favorite", "notes", "pitch"):
        if k in kw and kw[k] is not None:
            meta[k] = kw[k]
    _write_meta(d, meta)
    new = kw.get("name")
    if new and safe_name(new) != m["id"]:
        nd = _unique_dir(new)
        d.rename(nd)
        return get(nd.name)
    return get(m["id"])


def delete(mid: str):
    m = get(mid)
    shutil.rmtree(MODELS / m["id"])


def set_index(mid: str, index_file: Path) -> dict:
    m = get(mid)
    d = MODELS / m["id"]
    for old in d.glob("*.index"):
        old.unlink()
    shutil.copy2(index_file, d / index_file.name)
    return get(m["id"])


def _match_index(pth: Path, indexes: list[Path]) -> Path | None:
    stem = pth.stem.lower()
    base = re.sub(r"_\d+e_\d+s$", "", stem)            # όνομα_200e_4000s -> όνομα
    base = re.sub(r"_e\d+(_s\d+)?$", "", base)
    for cand in (stem, base):
        hits = [i for i in indexes if cand and cand in i.name.lower()]
        if hits:
            return sorted(hits, key=lambda p: (not p.name.startswith("added"), p.name))[0]
    # φάκελος του logs με το ίδιο όνομα (RVC WebUI: logs/<όνομα>/added_*.index)
    for i in indexes:
        if i.parent.name.lower() in (stem, base):
            return i
    return None


def import_paths(paths: list[Path], name: str | None = None, copy: bool = True) -> tuple[list[dict], list[str]]:
    """Εισάγει .pth/.index/.zip. Επιστρέφει (φωνές που μπήκαν, προειδοποιήσεις)."""
    warnings: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix="rvcimp_"))
    try:
        files: list[Path] = []
        for p in paths:
            p = Path(p)
            if p.is_dir():
                files += [f for f in p.rglob("*") if f.is_file()]
            elif p.suffix.lower() == ".zip":
                dest = tmp / safe_name(p.stem)
                try:
                    with zipfile.ZipFile(p) as z:
                        for member in z.infolist():
                            target = (dest / member.filename).resolve()
                            if not str(target).startswith(str(dest.resolve())):
                                raise LibraryError("Το zip έχει ύποπτες διαδρομές.")
                        z.extractall(dest)
                except zipfile.BadZipFile as e:
                    raise LibraryError(f"Το {p.name} δεν είναι σωστό zip.") from e
                files += [f for f in dest.rglob("*") if f.is_file()]
            else:
                files.append(p)
        pths = [f for f in files if f.suffix.lower() == ".pth" and not re.match(r"^[GD]_\d+\.pth$", f.name)]
        skipped = [f for f in files if f.suffix.lower() == ".pth" and re.match(r"^[GD]_\d+\.pth$", f.name)]
        if skipped and not pths:
            raise LibraryError("Βρέθηκαν μόνο checkpoints εκπαίδευσης (G_/D_). Χρειάζεται το μικρό .pth της φωνής.")
        indexes = [f for f in files if f.suffix.lower() == ".index"]
        if not pths:
            if indexes:
                raise LibraryError("Ανέβηκε μόνο .index. Ανέβασέ το μαζί με το .pth, ή πρόσθεσέ το σε υπάρχουσα φωνή.")
            raise LibraryError("Δεν βρέθηκε αρχείο .pth.")
        added = []
        for pth in pths:
            try:
                info = read_pth_info(pth)
            except LibraryError as e:
                warnings.append(str(e))
                continue
            idx = _match_index(pth, indexes) or (indexes[0] if len(pths) == 1 and len(indexes) == 1 else None)
            label = name if (name and len(pths) == 1) else re.sub(r"_\d+e_\d+s$", "", pth.stem)
            d = _unique_dir(label)
            d.mkdir(parents=True)
            op = shutil.copy2 if copy else shutil.move
            op(pth, d / f"{safe_name(d.name)}.pth")
            if idx:
                shutil.copy2(idx, d / idx.name)
            elif info.get("version"):
                warnings.append(f"Η φωνή «{d.name}» μπήκε χωρίς .index (δουλεύει, αλλά με λίγο λιγότερη ομοιότητα).")
            st = (d / f"{safe_name(d.name)}.pth").stat()
            _write_meta(d, {"name": label, "info": info, "added": time.time(),
                            "_pth": [f"{safe_name(d.name)}.pth", st.st_size, st.st_mtime]})
            added.append(get(d.name))
        return added, warnings
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def scan_folder(folder: str) -> tuple[list[dict], list[str]]:
    """Εισαγωγή από παλιά εγκατάσταση RVC (assets/weights + logs/*/added_*.index) ή οποιονδήποτε φάκελο."""
    root = Path(folder.strip().strip('"')).expanduser()
    if not root.is_dir():
        raise LibraryError(f"Δεν βρέθηκε ο φάκελος: {root}")
    pths, indexes = [], []
    for f in root.rglob("*"):
        if f.is_file():
            if f.suffix.lower() == ".pth" and not re.match(r"^[GD]_\d+\.pth$", f.name) and f.stat().st_size < 400e6:
                pths.append(f)
            elif f.suffix.lower() == ".index":
                indexes.append(f)
    if not pths:
        raise LibraryError("Δεν βρέθηκαν μοντέλα φωνής (.pth) σε αυτόν τον φάκελο.")
    existing = {m["info"].get("size") for m in listing()}
    added, warnings = [], []
    for pth in pths:
        if pth.stat().st_size in existing and (MODELS / safe_name(pth.stem)).exists():
            continue
        group = [pth]
        idx = _match_index(pth, indexes)
        if idx:
            group.append(idx)
        try:
            a, w = import_paths(group)
            added += a
            warnings += w
        except LibraryError as e:
            warnings.append(f"{pth.name}: {e}")
    return added, warnings
