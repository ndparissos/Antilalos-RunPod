"""Οι εργασίες: μετατροπή (φωνή / τραγούδι), διαχωρισμός, TTS, συγχώνευση, κατέβασμα φωνής."""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import audio, engine, jobs, library
from .paths import ENGINE, OUTPUTS, TRAINING, UPLOADS
from .settings import load as load_settings


def upload_path(fid: str) -> Path:
    fid = Path(str(fid)).name.split(".")[0]
    if not re.fullmatch(r"[0-9a-f]{12}", fid):
        raise ValueError("Λάθος αναγνωριστικό αρχείου.")
    hits = [p for p in UPLOADS.glob(f"{fid}.*") if p.suffix != ".json"]
    if not hits:
        raise FileNotFoundError("Το αρχείο δεν υπάρχει πια. Ανέβασέ το ξανά.")
    return hits[0]


def upload_name(fid: str) -> str:
    try:
        return json.loads((UPLOADS / f"{fid}.json").read_text(encoding="utf-8"))["name"]
    except (OSError, ValueError, KeyError):
        return upload_path(fid).name


def _out_dir(jid: str, label: str) -> Path:
    d = OUTPUTS / time.strftime("%Y-%m-%d") / f"{time.strftime('%H%M%S')}_{library.safe_name(label)[:40]}_{jid[:4]}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stem(name: str) -> str:
    return library.safe_name(Path(name).stem)[:50]


# ---------------------------------------------------------------- στόχος: φωνή RVC ή δείγμα + μηχανή zero-shot
def resolve_target(p: dict) -> dict:
    from . import references, xengines

    if p.get("reference"):
        ref = references.get(p["reference"])
        eid = p.get("engine") or "seedvc"
        if eid not in xengines.ENGINES:
            raise ValueError("Άγνωστη μηχανή.")
        return {"kind": "ref", "engine": eid, "name": ref["name"], "ref": ref,
                "label": f"{ref['name']} ({xengines.ENGINES[eid]['name']})"}
    m = library.get(p["model"])
    return {"kind": "rvc", "engine": "rvc", "name": m["name"], "model": m, "label": m["name"]}


def convert_with(target: dict, src: Path, dst: Path, o: dict, jid: str | None, singing: bool = False) -> Path:
    from . import xengines

    if target["kind"] == "rvc":
        if 0 < engine.vram_gb() < 12:
            xengines.unload_all()            # λίγη VRAM: κάτω οι μεγάλες μηχανές πριν το RVC
        return engine.convert_file(src, dst, target["model"], o)
    mono = dst.with_name(dst.stem + "_src_mono.wav")
    audio.to_wav(src, mono, sr=44100, mono=True)
    try:
        return xengines.convert(target["engine"], mono, Path(target["ref"]["path"]), dst, o, jid, singing)
    finally:
        mono.unlink(missing_ok=True)


# ---------------------------------------------------------------- μετατροπή
def run_convert(jid: str, p: dict):
    model = resolve_target(p)
    o = p.get("options", {})
    fmt = o.get("export_format", "WAV")
    files = p["files"]
    song = p.get("mode") == "song"
    total = len(files)
    for n, fid in enumerate(files):
        jobs.check(jid)
        src = upload_path(fid)
        name = _stem(upload_name(fid))
        base = n / total
        step = 1 / total
        out = _out_dir(jid, f"{name}_{model['name']}")
        work = out / "_work"
        work.mkdir(exist_ok=True)
        prefix = f"[{n + 1}/{total}] " if total > 1 else ""
        jobs.update(jid, stage=f"{prefix}Προετοιμασία «{name}»…", progress=base)
        wav = audio.to_wav(src, work / "input.wav")
        tag = library.safe_name(model["name"])

        if not song:
            voice_in = wav
            if o.get("dereverb") or o.get("denoise"):
                voice_in = _clean_voice(jid, wav, work, o, prefix, base, step)
            jobs.update(jid, stage=f"{prefix}Μετατροπή φωνής «{name}» → {model['name']}…", progress=base + step * 0.5)
            res = convert_with(model, voice_in, work / "converted.wav", o, jid, singing=bool(o.get("singing")))
            final = audio.export(res, out / f"{name} ({tag})", fmt)
            jobs.add_output(jid, final, f"{name} → {model['name']}")
        else:
            sets = load_settings()
            jobs.update(jid, stage=f"{prefix}Διαχωρισμός φωνής/μουσικής «{name}»…", progress=base + step * 0.05)
            stems = engine.separate(wav, work / "sep", o.get("separator_model") or sets["separator_model"],
                                    log=lambda s: jobs.log(jid, s))
            vocals = _pick(stems, ("vocals", "vocal"))
            inst = _pick(stems, ("instrumental", "other", "no_vocals", "inst"))
            if not vocals:
                raise RuntimeError(f"Ο διαχωρισμός δεν έβγαλε φωνή ({list(stems)}).")
            if not inst:
                others = [v for k, v in stems.items() if v != vocals]
                inst = audio.mix([(x, 0) for x in others], work / "inst_mix.wav") if others else None
            jobs.check(jid)
            lead, backing = vocals, None
            if o.get("karaoke"):
                jobs.update(jid, stage=f"{prefix}Χωρισμός κύριας φωνής από δεύτερες φωνές…", progress=base + step * 0.3)
                ks = engine.separate(vocals, work / "kar", o.get("karaoke_model") or sets["karaoke_model"],
                                     log=lambda s: jobs.log(jid, s))
                lead = _pick(ks, ("vocals", "lead", "karaoke")) or vocals
                backing = _pick(ks, ("instrumental", "backing", "other", "no_vocals"))
            if o.get("dereverb"):
                jobs.update(jid, stage=f"{prefix}Αφαίρεση reverb από τη φωνή…", progress=base + step * 0.45)
                ds = engine.separate(lead, work / "drv", o.get("dereverb_model") or sets["dereverb_model"],
                                     log=lambda s: jobs.log(jid, s))
                lead = _pick(ds, ("noreverb", "dry", "no reverb", "no_reverb")) or lead
            jobs.check(jid)
            engine.free_memory()
            jobs.update(jid, stage=f"{prefix}Μετατροπή φωνής → {model['name']}…", progress=base + step * 0.6)
            conv = convert_with(model, lead, work / "converted_vocals.wav", o, jid, singing=True)
            jobs.check(jid)
            jobs.update(jid, stage=f"{prefix}Μίξη…", progress=base + step * 0.9)
            semis = int(o.get("pitch", 0)) if o.get("shift_instrumental") else 0
            if inst and semis:
                inst = audio.pitch_shift(inst, work / "inst_shifted.wav", semis)
            if backing and semis:
                backing = audio.pitch_shift(backing, work / "backing_shifted.wav", semis)
            tracks = [(conv, float(o.get("vocals_gain", 0)))]
            if inst:
                tracks.append((inst, float(o.get("inst_gain", 0))))
            if backing:
                tracks.append((backing, float(o.get("backing_gain", -3))))
            mixed = audio.mix(tracks, work / "mix.wav")
            final = audio.export(mixed, out / f"{name} ({tag})", fmt)
            jobs.add_output(jid, final, f"Τελικό τραγούδι · {model['name']}")
            jobs.add_output(jid, audio.export(conv, out / f"{name} - φωνή ({tag})", fmt), "Μόνο η νέα φωνή")
            if inst:
                jobs.add_output(jid, audio.export(inst, out / f"{name} - μουσική", fmt), "Μόνο η μουσική")
            if backing:
                jobs.add_output(jid, audio.export(backing, out / f"{name} - δεύτερες φωνές", fmt), "Δεύτερες φωνές")
            if o.get("keep_original_vocals"):
                jobs.add_output(jid, audio.export(vocals, out / f"{name} - αρχική φωνή", fmt), "Αρχική φωνή")
        shutil.rmtree(work, ignore_errors=True)
        engine.free_memory()


def _clean_voice(jid, wav, work, o, prefix, base, step):
    sets = load_settings()
    cur = wav
    if o.get("denoise"):
        jobs.update(jid, stage=f"{prefix}Καθαρισμός θορύβου…", progress=base + step * 0.1)
        s = engine.separate(cur, work / "dn", sets["denoise_model"], log=lambda x: jobs.log(jid, x))
        cur = _pick(s, ("dry", "no noise", "no_noise", "vocals")) or cur
    if o.get("dereverb"):
        jobs.update(jid, stage=f"{prefix}Αφαίρεση reverb…", progress=base + step * 0.25)
        s = engine.separate(cur, work / "drv", sets["dereverb_model"], log=lambda x: jobs.log(jid, x))
        cur = _pick(s, ("noreverb", "dry", "no reverb", "no_reverb")) or cur
    engine.free_memory()
    return cur


def _norm(s: str) -> str:
    return s.lower().replace("-", "_").replace(" ", "_")


def _pick(stems: dict, keys) -> Path | None:
    for k in keys:
        for name, path in stems.items():
            if _norm(name) == _norm(k):
                return path
    for k in keys:
        for name, path in stems.items():
            n = _norm(name)
            if _norm(k) in n and (k.startswith("no") or not n.startswith("no")):
                return path
    return None


# ---------------------------------------------------------------- διαχωρισμός μόνο
def run_separate(jid: str, p: dict):
    sets = load_settings()
    for n, fid in enumerate(p["files"]):
        jobs.check(jid)
        src = upload_path(fid)
        name = _stem(upload_name(fid))
        out = _out_dir(jid, f"{name}_stems")
        work = out / "_work"
        work.mkdir(exist_ok=True)
        jobs.update(jid, stage=f"Διαχωρισμός «{name}»…", progress=n / len(p["files"]))
        wav = audio.to_wav(src, work / "input.wav")
        fmt = p.get("export_format", "WAV")
        stems = engine.separate(wav, work / "sep", p.get("model") or sets["separator_model"],
                                log=lambda s: jobs.log(jid, s))
        vocals = _pick(stems, ("vocals", "vocal"))
        for k, path in stems.items():
            if path == vocals:
                continue
            jobs.add_output(jid, audio.export(path, out / f"{name} - {_greek_stem(k)}", fmt), _greek_stem(k).capitalize())
        if vocals and p.get("karaoke"):
            jobs.update(jid, stage="Κύρια / δεύτερες φωνές…")
            ks = engine.separate(vocals, work / "kar", sets["karaoke_model"], log=lambda s: jobs.log(jid, s))
            lead = _pick(ks, ("vocals", "lead", "karaoke"))
            back = _pick(ks, ("instrumental", "backing", "other"))
            if lead:
                vocals = lead
            if back:
                jobs.add_output(jid, audio.export(back, out / f"{name} - δεύτερες φωνές", fmt), "Δεύτερες φωνές")
        if vocals and p.get("dereverb"):
            jobs.update(jid, stage="Αφαίρεση reverb…")
            ds = engine.separate(vocals, work / "drv", sets["dereverb_model"], log=lambda s: jobs.log(jid, s))
            vocals = _pick(ds, ("noreverb", "dry", "no_reverb")) or vocals
        if vocals:
            jobs.add_output(jid, audio.export(vocals, out / f"{name} - φωνή", fmt), "Φωνή")
        shutil.rmtree(work, ignore_errors=True)
        engine.free_memory()


def _greek_stem(k: str) -> str:
    return {"vocals": "φωνή", "instrumental": "μουσική", "other": "άλλα", "drums": "ντραμς", "bass": "μπάσο",
            "guitar": "κιθάρα", "piano": "πιάνο", "no reverb": "χωρίς reverb", "noreverb": "χωρίς reverb",
            "reverb": "reverb", "dry": "καθαρό", "no noise": "χωρίς θόρυβο", "noise": "θόρυβος"}.get(k, k)


# ---------------------------------------------------------------- κείμενο σε φωνή
def run_tts(jid: str, p: dict):
    out = _out_dir(jid, "tts")
    tts_wav = out / "tts.wav"
    jobs.update(jid, stage="Δημιουργία ομιλίας (Edge TTS)…", progress=0.1)
    cmd = [sys.executable, str(ENGINE / "rvc" / "lib" / "tools" / "tts.py"), "--tts-text", p["text"],
           "--tts-voice", p.get("voice") or "el-GR-AthinaNeural", "--tts-rate", str(int(p.get("rate", 0))),
           "--output-tts-path", str(tts_wav)]
    r = subprocess.run(cmd, cwd=str(ENGINE), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       **audio._NOWIN)
    if r.returncode != 0 or not tts_wav.exists():
        raise RuntimeError("Το TTS απέτυχε (θέλει internet): " + (r.stderr or r.stdout)[-500:])
    fmt = p.get("options", {}).get("export_format", "WAV")
    if p.get("model") or p.get("reference"):
        model = resolve_target(p)
        jobs.update(jid, stage=f"Μετατροπή στη φωνή {model['name']}…", progress=0.5)
        res = convert_with(model, tts_wav, out / "converted.wav", p.get("options", {}), jid)
        jobs.add_output(jid, audio.export(res, out / f"ομιλία ({library.safe_name(model['name'])})", fmt),
                        f"Ομιλία · {model['name']}")
        (out / "converted.wav").unlink(missing_ok=True)
    else:
        jobs.add_output(jid, audio.export(tts_wav, out / "ομιλία", fmt), "Ομιλία (χωρίς RVC)")
    if p.get("model") or p.get("reference"):
        tts_wav.unlink(missing_ok=True)


# ---------------------------------------------------------------- συγχώνευση φωνών
def run_blend(jid: str, p: dict):
    a, b = library.get(p["a"]), library.get(p["b"])
    name = library.safe_name(p.get("name") or f"{a['name']} + {b['name']}")
    jobs.update(jid, stage="Συγχώνευση…", progress=0.3)
    from rvc.train.process.model_blender import model_blender

    res = model_blender(name, a["pth"], b["pth"], float(p.get("ratio", 0.5)))
    msg, path = res if isinstance(res, tuple) else (res, None)
    jobs.log(jid, str(msg))
    if "sample rates" in str(msg):
        raise RuntimeError("Οι δύο φωνές έχουν διαφορετικό sample rate (π.χ. 40k και 48k) και δεν συγχωνεύονται.")
    if "architectures" in str(msg):
        raise RuntimeError("Οι δύο φωνές έχουν διαφορετική αρχιτεκτονική (π.χ. v1 και v2) και δεν συγχωνεύονται.")
    if not path or not Path(path).exists():
        raise RuntimeError(str(msg) or "Η συγχώνευση απέτυχε (τα μοντέλα πρέπει να έχουν ίδια αρχιτεκτονική/sample rate).")
    added, _ = library.import_paths([Path(path)], name=name, copy=False)
    jobs.update(jid, result={"models": [m["id"] for m in added]})


# ---------------------------------------------------------------- κατέβασμα φωνής από link
def run_download(jid: str, p: dict):
    from rvc.lib.tools import model_download as md

    zips = Path(md.zips_path)
    for f in zips.glob("*"):
        if f.is_file():
            f.unlink()
    jobs.update(jid, stage="Κατέβασμα…", progress=0.1)
    url = p["url"].strip()
    if "huggingface.co" in url and "/resolve/" not in url and "/blob/" not in url and not url.endswith(".zip"):
        md.download_from_huggingface(url)
        res = "downloaded"
    else:
        res = md.download_from_url(url)
    if res != "downloaded":
        raise RuntimeError("Δεν κατέβηκε. Υποστηρίζονται links από Hugging Face, Google Drive, Mediafire, Pixeldrain και απευθείας links.")
    files = [f for f in zips.iterdir() if f.is_file()]
    if not files:
        raise RuntimeError("Δεν βρέθηκε αρχείο μετά το κατέβασμα.")
    jobs.update(jid, stage="Εισαγωγή στη βιβλιοθήκη…", progress=0.8)
    added, warnings = library.import_paths(files, name=p.get("name") or None, copy=False)
    for w in warnings:
        jobs.log(jid, "⚠ " + w)
    for f in files:
        f.unlink(missing_ok=True)
    jobs.update(jid, result={"models": [m["id"] for m in added]})


# ---------------------------------------------------------------- εξαγωγή ONNX
def run_onnx(jid: str, p: dict):
    m = library.get(p["model"])
    out = _out_dir(jid, f"{m['name']}_onnx")
    from rvc.lib.tools.onnx_export import onnx_exporter

    jobs.update(jid, stage="Εξαγωγή σε ONNX…", progress=0.3)
    dst = out / f"{library.safe_name(m['name'])}.onnx"
    onnx_exporter(m["pth"], str(dst), is_half=False, device="cpu")
    if not dst.exists():
        raise RuntimeError("Η εξαγωγή ONNX απέτυχε.")
    jobs.add_output(jid, dst, "Μοντέλο ONNX")


_ = TRAINING
