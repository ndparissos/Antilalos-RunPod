"""Antilalos: FastAPI server + στατικό UI."""

from . import paths  # noqa: F401  (πρέπει πρώτο: στήνει το περιβάλλον της μηχανής)

import asyncio
import hashlib
import hmac
import io
import json
import os
import re
import mimetypes
import shutil
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import engine, jobs, library, live, references, tasks, training, xengines
from . import settings as st
from .edition import EDITION
from .paths import DATA, ENGINE, IS_LOCAL, OUTPUTS, RECORDINGS, ROOT, UPLOADS
from .version import VERSION

STATIC = ROOT / "static"
mimetypes.add_type("text/javascript", ".js")


@asynccontextmanager
async def lifespan(_app):
    jobs.install_tee()
    engine.ensure_prerequisites_job()
    yield
    live.device_stop()
    xengines.unload_all()
    jobs.save()


app = FastAPI(title="Antilalos", lifespan=lifespan)

# ------------------------------------------------------------------ κωδικός (υποχρεωτικός στο RunPod: το link είναι δημόσιο)
PASSWORD = os.environ.get("ANTILALOS_PASSWORD", "")
_TOKEN = hmac.new(PASSWORD.encode(), b"antilalos", hashlib.sha256).hexdigest() if PASSWORD else ""
_OPEN = ("/login", "/api/login", "/style.css")


def _authed(cookies) -> bool:
    return not PASSWORD or hmac.compare_digest(cookies.get("antilalos_auth", ""), _TOKEN)


@app.middleware("http")
async def _auth(request: Request, call_next):
    if PASSWORD and not request.url.path.startswith(_OPEN) and not _authed(request.cookies):
        if request.url.path.startswith(("/api/", "/files/")):
            return JSONResponse({"detail": "Χρειάζεται σύνδεση."}, status_code=401)
        return RedirectResponse("/login")
    return await call_next(request)


@app.get("/login")
def login_page():
    return HTMLResponse(LOGIN_HTML)


@app.post("/api/login")
async def login(req: Request):
    body = await req.json()
    if not PASSWORD or not hmac.compare_digest(str(body.get("password", "")), PASSWORD):
        await asyncio.sleep(1)
        raise HTTPException(401, "Λάθος κωδικός.")
    r = JSONResponse({"ok": True})
    r.set_cookie("antilalos_auth", _TOKEN, max_age=60 * 60 * 24 * 30, httponly=True, samesite="lax", secure=True)
    return r


LOGIN_HTML = """<!doctype html><html lang="el"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Αντίλαλος</title><link rel="stylesheet" href="/style.css"></head><body style="display:grid;place-items:center;min-height:100vh">
<form id="f" style="width:min(340px,90vw);display:flex;flex-direction:column;gap:14px">
<h1 style="margin:0;font-size:28px">Αντίλαλος</h1><p class="hint" style="margin:0">Βάλε τον κωδικό που όρισες στο template του RunPod (ANTILALOS_PASSWORD).</p>
<input type="password" id="p" placeholder="Κωδικός" autofocus><button class="btn go">Είσοδος</button><p id="e" style="color:var(--bad);margin:0"></p></form>
<script>document.getElementById('f').onsubmit=async(e)=>{e.preventDefault();const r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:document.getElementById('p').value})});if(r.ok)location.href='/';else document.getElementById('e').textContent='Λάθος κωδικός.'}</script></body></html>"""


@app.exception_handler(library.LibraryError)
async def _lib_err(_r, e):
    return JSONResponse({"detail": str(e)}, status_code=400)


@app.exception_handler(FileNotFoundError)
async def _nf_err(_r, e):
    return JSONResponse({"detail": str(e)}, status_code=404)


@app.exception_handler(ValueError)
async def _val_err(_r, e):
    return JSONResponse({"detail": str(e)}, status_code=400)


# ------------------------------------------------------------------ κατάσταση
_tts_voices = None


def tts_voices():
    global _tts_voices
    if _tts_voices is None:
        try:
            data = json.loads((ENGINE / "rvc/lib/tools/tts_voices.json").read_text(encoding="utf-8"))
            _tts_voices = sorted(({"id": v["ShortName"], "gender": v.get("Gender", ""), "locale": v.get("Locale", "")}
                                  for v in data), key=lambda v: (not v["id"].startswith("el-"), v["id"]))
        except (OSError, ValueError):
            _tts_voices = [{"id": "el-GR-AthinaNeural", "gender": "Female", "locale": "el-GR"}]
    return _tts_voices


_gpu = None


@app.get("/api/state")
def state():
    global _gpu
    if _gpu is None:
        _gpu = engine.gpu_info()
    return {
        "version": VERSION, "edition": EDITION, "local": IS_LOCAL, "gpu": _gpu,
        "applio": (ENGINE / "APPLIO_COMMIT").read_text().strip()[:8] if (ENGINE / "APPLIO_COMMIT").exists() else "",
        "missing": engine.prerequisites_missing(), "settings": st.load(),
        "choices": {"f0": engine.F0_METHODS, "embedders": engine.EMBEDDERS, "separators": engine.SEPARATORS,
                    "karaoke": engine.KARAOKE, "dereverb": engine.DEREVERB, "denoise": engine.DENOISE,
                    "formats": ["WAV", "MP3", "FLAC", "OGG", "M4A"]},
        "data_dir": str(DATA),
    }


@app.get("/api/tts-voices")
def get_tts_voices():
    return tts_voices()


@app.put("/api/settings")
async def put_settings(req: Request):
    return st.save(await req.json())


@app.post("/api/setup")
def setup():
    j = engine.ensure_prerequisites_job()
    return {"job": j, "missing": engine.prerequisites_missing()}


# ------------------------------------------------------------------ ανεβάσματα
async def _save_upload(f: UploadFile) -> dict:
    fid = uuid.uuid4().hex[:12]
    name = Path(f.filename or "file").name
    ext = Path(name).suffix.lower()[:8] or ".bin"
    dest = UPLOADS / f"{fid}{ext}"
    with open(dest, "wb") as out:
        while chunk := await f.read(4 << 20):
            out.write(chunk)
    (UPLOADS / f"{fid}.json").write_text(json.dumps({"name": name, "time": time.time()}, ensure_ascii=False),
                                         encoding="utf-8")
    from . import audio

    dur = 0.0
    if ext in (".wav", ".flac", ".ogg", ".mp3"):
        dur = audio.duration(dest)
    return {"id": fid, "name": name, "size": dest.stat().st_size, "duration": round(dur, 1),
            "url": f"/files/uploads/{dest.name}"}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...)):
    return [await _save_upload(f) for f in files]


# ανέβασμα σε κομμάτια: το proxy του RunPod δεν δέχεται αιτήματα πάνω από ~100 MB
STAGE = UPLOADS / ".stage"
STAGE.mkdir(exist_ok=True)


def _uid(uid: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{16}", uid or ""):
        raise HTTPException(400, "Λάθος αναγνωριστικό.")
    return uid


@app.post("/api/chunk/{uid}")
async def chunk(uid: str, request: Request, offset: int = 0):
    p = STAGE / _uid(uid)
    size = p.stat().st_size if p.exists() else 0
    if offset != size:
        raise HTTPException(409, f"offset {offset} != {size}")
    with open(p, "ab") as out:
        async for part in request.stream():
            out.write(part)
    return {"size": p.stat().st_size}


def _staged(items: list[dict]) -> tuple[Path, list[Path]]:
    tmp = STAGE / f"set_{uuid.uuid4().hex[:8]}"
    tmp.mkdir()
    out = []
    for it in items:
        src = STAGE / _uid(it.get("uid", ""))
        if not src.exists():
            raise HTTPException(400, "Το ανέβασμα δεν ολοκληρώθηκε. Ξαναδοκίμασε.")
        dst = tmp / library.safe_name(Path(it.get("name") or "file").name)
        src.replace(dst)
        out.append(dst)
    return tmp, out


@app.post("/api/upload/finish")
async def upload_finish(req: Request):
    body = await req.json()
    tmp, files = _staged([body])
    try:
        fid = uuid.uuid4().hex[:12]
        f = files[0]
        ext = f.suffix.lower()[:8] or ".bin"
        dest = UPLOADS / f"{fid}{ext}"
        f.replace(dest)
        (UPLOADS / f"{fid}.json").write_text(json.dumps({"name": body.get("name") or f.name, "time": time.time()},
                                                        ensure_ascii=False), encoding="utf-8")
        from . import audio

        dur = audio.duration(dest) if ext in (".wav", ".flac", ".ogg", ".mp3") else 0.0
        return {"id": fid, "name": body.get("name") or f.name, "size": dest.stat().st_size, "duration": round(dur, 1)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/models/import-staged")
async def models_import_staged(req: Request):
    body = await req.json()
    tmp, files = _staged(body.get("files") or [])
    try:
        added, warnings = library.import_paths(files, name=body.get("name") or None, copy=False)
        return {"added": added, "warnings": warnings}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/models/{mid}/index-staged")
async def models_index_staged(mid: str, req: Request):
    body = await req.json()
    if not (body.get("name") or "").lower().endswith(".index"):
        raise HTTPException(400, "Χρειάζεται αρχείο .index")
    tmp, files = _staged([body])
    try:
        return library.set_index(mid, files[0])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/datasets/{name}/add-staged")
async def dataset_add_staged(name: str, req: Request):
    body = await req.json()
    tmp, files = _staged(body.get("files") or [])
    try:
        return training.add_to_dataset(name, files)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ βιβλιοθήκη φωνών
@app.get("/api/models")
def models():
    return library.listing()


@app.post("/api/models/import")
async def models_import(files: list[UploadFile] = File(...), name: str = Form("")):
    saved = []
    tmp = UPLOADS / f"imp_{uuid.uuid4().hex[:8]}"
    tmp.mkdir()
    try:
        for f in files:
            p = tmp / library.safe_name(Path(f.filename or "file").name)
            with open(p, "wb") as out:
                while chunk := await f.read(4 << 20):
                    out.write(chunk)
            saved.append(p)
        added, warnings = library.import_paths(saved, name=name or None, copy=False)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"added": added, "warnings": warnings}


@app.post("/api/models/scan")
async def models_scan(req: Request):
    if not IS_LOCAL:
        raise HTTPException(400, "Η σάρωση φακέλου υπάρχει μόνο στην τοπική έκδοση.")
    body = await req.json()
    added, warnings = library.scan_folder(body.get("folder", ""))
    return {"added": added, "warnings": warnings}


@app.post("/api/models/download")
async def models_download(req: Request):
    body = await req.json()
    if not (body.get("url") or "").startswith("http"):
        raise HTTPException(400, "Δώσε ένα link (https://…).")
    return jobs.submit("download", "Κατέβασμα φωνής", tasks.run_download, body, lane="io")


@app.patch("/api/models/{mid}")
async def models_update(mid: str, req: Request):
    body = await req.json()
    return library.update(mid, **{k: body.get(k) for k in ("name", "favorite", "notes", "pitch")})


@app.delete("/api/models/{mid}")
def models_delete(mid: str):
    library.delete(mid)
    return {"ok": True}


@app.post("/api/models/{mid}/index")
async def models_index(mid: str, file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith(".index"):
        raise HTTPException(400, "Χρειάζεται αρχείο .index")
    tmp = UPLOADS / f"{uuid.uuid4().hex[:8]}_{library.safe_name(Path(file.filename).name)}"
    with open(tmp, "wb") as out:
        out.write(await file.read())
    try:
        return library.set_index(mid, tmp)
    finally:
        tmp.unlink(missing_ok=True)


@app.get("/api/models/{mid}/zip")
def models_zip(mid: str):
    m = library.get(mid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.write(m["pth"], Path(m["pth"]).name)
        if m["index"]:
            z.write(m["index"], Path(m["index"]).name)
    buf.seek(0)
    fname = library.safe_name(m["name"]) + ".zip"
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_q(fname)}"})


def _q(s):
    from urllib.parse import quote

    return quote(s)


# ------------------------------------------------------------------ εργασίες
def _need_model(body):
    if not body.get("model") and not body.get("reference"):
        raise HTTPException(400, "Διάλεξε φωνή.")
    t = tasks.resolve_target(body)
    if t["kind"] == "ref" and not xengines.installed(t["engine"]):
        raise HTTPException(400, f"Η μηχανή {xengines.ENGINES[t['engine']]['name']} δεν είναι εγκατεστημένη. Πήγαινε στις «Μηχανές».")
    return t


@app.post("/api/convert")
async def convert(req: Request):
    body = await req.json()
    m = _need_model(body)
    if not body.get("files"):
        raise HTTPException(400, "Ανέβασε τουλάχιστον ένα αρχείο ήχου.")
    for f in body["files"]:
        tasks.upload_path(f)
    names = [tasks.upload_name(f) for f in body["files"]]
    title = (names[0] if len(names) == 1 else f"{len(names)} αρχεία") + f" → {m['label']}"
    kind = "song" if body.get("mode") == "song" else "convert"
    return jobs.submit(kind, title, tasks.run_convert, body)


@app.post("/api/separate")
async def separate(req: Request):
    body = await req.json()
    if not body.get("files"):
        raise HTTPException(400, "Ανέβασε τουλάχιστον ένα τραγούδι.")
    names = [tasks.upload_name(f) for f in body["files"]]
    return jobs.submit("separate", "Διαχωρισμός: " + ", ".join(names)[:60], tasks.run_separate, body)


@app.post("/api/tts")
async def tts(req: Request):
    body = await req.json()
    if not (body.get("text") or "").strip():
        raise HTTPException(400, "Γράψε κείμενο.")
    if body.get("model") or body.get("reference"):
        _need_model(body)
    return jobs.submit("tts", "Κείμενο: " + body["text"].strip()[:50], tasks.run_tts, body)


@app.post("/api/blend")
async def blend(req: Request):
    body = await req.json()
    library.get(body["a"])
    library.get(body["b"])
    return jobs.submit("blend", f"Συγχώνευση φωνών ({body.get('name') or ''})", tasks.run_blend, body)


@app.post("/api/onnx")
async def onnx(req: Request):
    body = await req.json()
    m = library.get(body["model"])
    return jobs.submit("onnx", f"ONNX: {m['name']}", tasks.run_onnx, body)


@app.get("/api/jobs")
def jobs_list(since: float = 0):
    return jobs.listing(since)


@app.get("/api/jobs/{jid}")
def jobs_get(jid: str):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, "Δεν βρέθηκε.")
    return j


@app.post("/api/jobs/{jid}/cancel")
def jobs_cancel(jid: str):
    jobs.cancel(jid)
    return {"ok": True}


@app.delete("/api/jobs/{jid}")
def jobs_delete(jid: str, files: bool = False):
    j = jobs.get(jid)
    if j and files:
        for o in j.get("outputs", []):
            p = (DATA / o["path"]).resolve()
            if p.is_relative_to(OUTPUTS.resolve()):
                p.unlink(missing_ok=True)
                try:
                    p.parent.rmdir()
                except OSError:
                    pass
    jobs.delete(jid)
    return {"ok": True}


# ------------------------------------------------------------------ μηχανές zero-shot
@app.get("/api/engines")
def engines_list():
    return xengines.status()


@app.post("/api/engines/{eid}/install")
def engines_install(eid: str):
    if eid not in xengines.ENGINES:
        raise HTTPException(404, "Άγνωστη μηχανή.")
    for j in jobs.listing():
        if j["kind"] == "engine-install" and j["status"] in ("queued", "running"):
            raise HTTPException(400, "Γίνεται ήδη μια εγκατάσταση. Περίμενε να τελειώσει.")
    return jobs.submit("engine-install", f"Εγκατάσταση {xengines.ENGINES[eid]['name']}", xengines.run_install,
                       {"engine": eid}, lane="train" if not jobs.busy("train") else "io")


@app.delete("/api/engines/{eid}")
def engines_uninstall(eid: str):
    xengines.uninstall(eid)
    return {"ok": True}


@app.post("/api/engines/unload")
def engines_unload():
    xengines.unload_all()
    return {"ok": True}


@app.get("/api/references")
def refs_list():
    return references.listing()


@app.post("/api/references")
async def refs_add(req: Request):
    body = await req.json()
    tasks.upload_path(body.get("file", ""))
    return jobs.submit("reference", "Νέο δείγμα: " + (body.get("name") or tasks.upload_name(body["file"]))[:50],
                       references.run_add, body)


@app.patch("/api/references/{rid}")
async def refs_rename(rid: str, req: Request):
    return references.rename(rid, (await req.json()).get("name") or rid)


@app.delete("/api/references/{rid}")
def refs_delete(rid: str):
    references.delete(rid)
    return {"ok": True}


# ------------------------------------------------------------------ εκπαίδευση
@app.get("/api/train/projects")
def train_projects():
    return training.projects()


@app.get("/api/datasets")
def datasets():
    return training.datasets()


@app.post("/api/datasets/{name}/upload")
async def dataset_upload(name: str, files: list[UploadFile] = File(...)):
    tmp = UPLOADS / f"ds_{uuid.uuid4().hex[:8]}"
    tmp.mkdir()
    try:
        saved = []
        for f in files:
            p = tmp / library.safe_name(Path(f.filename or "file").name)
            with open(p, "wb") as out:
                while chunk := await f.read(4 << 20):
                    out.write(chunk)
            saved.append(p)
        return training.add_to_dataset(name, saved)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.delete("/api/datasets/{name}")
def dataset_delete(name: str):
    d = (paths.DATASETS / library.safe_name(name)).resolve()
    if d.parent == paths.DATASETS.resolve() and d.is_dir():
        shutil.rmtree(d)
    return {"ok": True}


@app.post("/api/train")
async def train(req: Request):
    body = await req.json()
    if not (body.get("name") or "").strip():
        raise HTTPException(400, "Δώσε όνομα στη φωνή.")
    if jobs.busy("train"):
        raise HTTPException(400, "Τρέχει ήδη μια εκπαίδευση ή εγκατάσταση μηχανής. Περίμενε να τελειώσει ή ακύρωσέ την.")
    body["name"] = library.safe_name(body["name"])
    return jobs.submit("train", f"Εκπαίδευση: {body['name']}", training.run_train, body, lane="train")


@app.post("/api/train/{name}/publish")
async def train_publish(name: str, req: Request):
    body = await req.json() if (await req.body()) else {}
    return training.publish(name, body.get("weight"), body.get("as_name") or None)


@app.post("/api/train/{name}/steps")
async def train_steps(name: str, req: Request):
    """Ένα ή περισσότερα βήματα μόνα τους (π.χ. μόνο index), με τις ρυθμίσεις της φόρμας."""
    body = await req.json()
    body["name"] = library.safe_name(name)
    if not body.get("steps"):
        raise HTTPException(400, "Διάλεξε βήμα.")
    if jobs.busy("train"):
        raise HTTPException(400, "Τρέχει ήδη μια εκπαίδευση ή εγκατάσταση μηχανής. Περίμενε να τελειώσει ή ακύρωσέ την.")
    names = {"preprocess": "προεπεξεργασία", "extract": "εξαγωγή", "train": "εκπαίδευση", "index": "index"}
    t = " + ".join(names.get(x, x) for x in body["steps"] if x in names)
    return jobs.submit("train", f"{body['name']}: {t}", training.run_train, body, lane="train")


@app.get("/api/train/{name}/curves")
def train_curves(name: str):
    return training.curves(name)


@app.get("/api/train/{name}/sample/{step}")
def train_sample(name: str, step: int):
    from fastapi.responses import Response

    return Response(training.sample_wav(name, step), media_type="audio/wav")


@app.get("/api/train/{name}/settings")
def train_settings(name: str):
    return training.saved_settings(name)


@app.get("/api/train/defaults")
def train_defaults():
    return {"defaults": training.DEFAULTS, "rates": training.RATES}


# ------------------------------------------------------------------ pretrained & embedders
# ------------------------------------------------------------------ Seed-VC fine-tuning
@app.post("/api/seedvc/finetune")
async def seedvc_finetune(req: Request):
    from . import seedvc_ft

    body = await req.json()
    if not body.get("reference") or body["reference"] == "__new__":
        body["reference"] = "__new__"
        if not (body.get("name") or "").strip():
            raise HTTPException(400, "Δώσε όνομα (θα γίνει και το όνομα του νέου δείγματος).")
    if jobs.busy("train"):
        raise HTTPException(400, "Τρέχει ήδη μια εκπαίδευση ή εγκατάσταση μηχανής. Περίμενε να τελειώσει ή ακύρωσέ την.")
    kinds = ", ".join(seedvc_ft.KINDS[k]["label"] for k in body.get("kinds") or [] if k in seedvc_ft.KINDS)
    who = body.get("name") if body["reference"] == "__new__" else body["reference"]
    return jobs.submit("train", f"Seed-VC fine-tuning: {who} ({kinds})", seedvc_ft.run_finetune, body,
                       lane="train")


@app.delete("/api/references/{rid}/ft/{kind}")
def seedvc_ft_delete(rid: str, kind: str):
    from . import seedvc_ft

    seedvc_ft.delete(rid, kind)
    return {"ok": True}


# ------------------------------------------------------------------ YouTube
@app.post("/api/youtube")
async def youtube_fetch(req: Request):
    from . import youtube

    body = await req.json()
    if not (body.get("url") or "").strip():
        raise HTTPException(400, "Βάλε link.")
    t = body.get("target", "upload")
    if t == "dataset":
        body["dataset"] = library.safe_name(body.get("dataset") or "")
        if not body["dataset"]:
            raise HTTPException(400, "Δώσε πρώτα όνομα στη φωνή.")
    titles = {"upload": "YouTube", "dataset": f"YouTube → dataset {body.get('dataset', '')}", "reference": "YouTube → δείγμα"}
    return jobs.submit("youtube", titles.get(t, "YouTube"), youtube.run_fetch, body, lane="io")


@app.get("/api/youtube/status")
def youtube_status():
    from . import youtube

    return youtube.status()


@app.post("/api/youtube/cookies")
async def youtube_cookies(req: Request):
    from . import youtube

    body = await req.json()
    tmp, files = _staged([body])
    try:
        youtube.set_cookies(files[0])
        return youtube.status()
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.delete("/api/youtube/cookies")
def youtube_cookies_delete():
    from . import youtube

    youtube.clear_cookies()
    return youtube.status()


@app.post("/api/youtube/update")
def youtube_update():
    from . import youtube

    return jobs.submit("update", "Ενημέρωση yt-dlp", youtube.run_update, {}, lane="io")


@app.get("/api/pretrained")
def pretrained_list():
    return training.pretrained_list()


@app.post("/api/pretrained/staged")
async def pretrained_staged(req: Request):
    body = await req.json()
    name = library.safe_name(body.get("name") or "")
    if not name:
        raise HTTPException(400, "Δώσε όνομα.")
    items = body.get("files") or []
    tmp, files = _staged(items)
    try:
        d = training.PRETRAINED / name
        d.mkdir(parents=True, exist_ok=True)
        for it, f in zip(items, files):
            kind = (it.get("kind") or "").upper()
            if kind not in ("G", "D"):
                n = f.name.upper()
                kind = "D" if n.startswith("D") or "_D" in n or "D_" in n else "G"
            shutil.move(str(f), d / f"{kind}.pth")
        return training.finish_pretrained(name, body)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/pretrained/download")
async def pretrained_download(req: Request):
    body = await req.json()
    if not (body.get("name") and body.get("g_url") and body.get("d_url")):
        raise HTTPException(400, "Δώσε όνομα και τα δύο links (G και D).")
    return jobs.submit("download", f"Pretrained: {body['name']}", training.run_add_pretrained, body, lane="io")


@app.delete("/api/pretrained/{pid}")
def pretrained_delete(pid: str):
    training.delete_pretrained(pid)
    return {"ok": True}


@app.get("/api/embedders/custom")
def embedders_custom():
    return training.embedders_list()


@app.post("/api/embedders/custom/staged")
async def embedders_custom_add(req: Request):
    body = await req.json()
    if not (body.get("name") or "").strip():
        raise HTTPException(400, "Δώσε όνομα στον embedder.")
    tmp, files = _staged(body.get("files") or [])
    try:
        return training.add_embedder(body["name"], files)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.delete("/api/embedders/custom/{eid}")
def embedders_custom_delete(eid: str):
    training.delete_embedder(eid)
    return {"ok": True}


@app.delete("/api/train/{name}")
def train_delete(name: str):
    training.delete_project(name)
    return {"ok": True}


# ------------------------------------------------------------------ live
@app.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    if not _authed(ws.cookies):
        await ws.close(code=4401)
        return
    await live.browser_session(ws)


@app.get("/api/live/status")
def live_status():
    return live.status()


@app.get("/api/live/devices")
def live_devices():
    return live.devices()


@app.post("/api/live/devices/start")
async def live_dev_start(req: Request):
    try:
        return live.device_start(await req.json())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/live/devices/stop")
def live_dev_stop():
    return live.device_stop()


@app.post("/api/live/devices/config")
async def live_dev_config(req: Request):
    try:
        return live.device_config(await req.json())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/live/devices/record")
async def live_dev_record(req: Request):
    return live.device_record(bool((await req.json()).get("on")))


@app.get("/api/recordings")
def recordings():
    items = sorted(RECORDINGS.glob("*.wav"), key=lambda p: p.stat().st_mtime, reverse=True)
    from . import audio

    return [{"name": p.name, "path": f"recordings/{p.name}", "size": p.stat().st_size,
             "duration": round(audio.duration(p), 1), "time": p.stat().st_mtime} for p in items[:100]]


@app.delete("/api/recordings/{name}")
def recordings_delete(name: str):
    (RECORDINGS / Path(name).name).unlink(missing_ok=True)
    return {"ok": True}


# ------------------------------------------------------------------ αρχεία
@app.get("/files/{rel:path}")
def files(rel: str, download: bool = False):
    p = (DATA / rel).resolve()
    allowed = [OUTPUTS, RECORDINGS, UPLOADS, references.REFS]
    if not any(p.is_relative_to(a.resolve()) for a in allowed) or not p.is_file():
        raise HTTPException(404, "Δεν βρέθηκε.")
    if download:
        return FileResponse(p, filename=p.name)
    return FileResponse(p)


@app.post("/api/open-folder")
async def open_folder(req: Request):
    """Ανοίγει τον φάκελο στον Explorer (μόνο τοπικά)."""
    if not IS_LOCAL:
        raise HTTPException(400, "Μόνο τοπικά.")
    import os
    import subprocess
    import sys

    rel = (await req.json()).get("path", "")
    p = (DATA / rel).resolve() if rel else DATA
    if p.is_file():
        p = p.parent
    if not p.is_relative_to(DATA.resolve()):
        raise HTTPException(400, "Μη έγκυρος φάκελος.")
    if sys.platform == "win32":
        os.startfile(str(p))  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", str(p)])
    return {"ok": True}


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
