"""Ήχος από YouTube (και άλλα sites που υποστηρίζει το yt-dlp)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import audio, jobs
from .paths import DATA, UPLOADS

COOKIES = DATA / "youtube_cookies.txt"
MAX_SECONDS = 3 * 3600


def _deno() -> str | None:
    exe = "deno.exe" if os.name == "nt" else "deno"
    for c in (Path(sys.executable).parent / exe, Path(sys.prefix) / "Scripts" / exe, Path(sys.prefix) / "bin" / exe):
        if c.exists():
            return str(c)
    return shutil.which("deno")


def _clean_url(url: str) -> str:
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        raise RuntimeError("Βάλε ένα link που ξεκινά με https:// (π.χ. από το YouTube).")
    return url


def _friendly(e: Exception) -> str:
    s = str(e)
    low = s.lower()
    if "sign in to confirm" in low or "not a bot" in low:
        return ("Το YouTube ζητά επιβεβαίωση ότι δεν είσαι bot (συμβαίνει συχνά σε servers όπως το RunPod). "
                "Βάλε cookies από τον browser σου στις Ρυθμίσεις → YouTube και ξαναδοκίμασε.")
    if "private video" in low or "members-only" in low or "sign in" in low:
        return "Το βίντεο είναι ιδιωτικό ή θέλει σύνδεση. Βάλε cookies στις Ρυθμίσεις → YouTube."
    if "unavailable" in low:
        return "Το βίντεο δεν είναι διαθέσιμο (σβήστηκε ή δεν επιτρέπεται στη χώρα σου)."
    if any(k in low for k in ("unable to connect", "timed out", "getaddrinfo", "name resolution", "network is unreachable",
                              "connection refused", "proxy")):
        return "Δεν μπορώ να συνδεθώ στο YouTube. Έλεγξε τη σύνδεση στο internet και ξαναδοκίμασε."
    if "unsupported url" in low:
        return "Αυτό το link δεν υποστηρίζεται."
    if "http error 403" in low or "signature" in low or "n challenge" in low:
        return "Το YouTube άλλαξε κάτι και το yt-dlp χρειάζεται ενημέρωση: Ρυθμίσεις → YouTube → «Ενημέρωσε το yt-dlp»."
    return s.replace("ERROR: ", "")


def download(jid: str, url: str, work: Path) -> tuple[Path, str]:
    """Κατεβάζει τον καλύτερο ήχο και επιστρέφει (αρχείο, τίτλο)."""
    import yt_dlp

    url = _clean_url(url)
    work.mkdir(parents=True, exist_ok=True)

    def hook(d):
        jobs.check(jid)
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total:
                jobs.update(jid, progress=0.05 + 0.6 * done / total,
                            stage=f"Κατέβασμα από YouTube: {done >> 20}/{total >> 20} MB")

    opts = {
        "format": "bestaudio/best",
        "outtmpl": str(work / "src.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
        "restrictfilenames": True,
        "socket_timeout": 30,
        "retries": 3,
    }
    try:
        opts["ffmpeg_location"] = audio.ffmpeg()
    except RuntimeError:
        pass
    deno = _deno()
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}
    if COOKIES.exists():
        opts["cookiefile"] = str(COOKIES)
    jobs.update(jid, stage="YouTube: πληροφορίες βίντεο…", progress=0.02)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist":
                entries = [e for e in (info.get("entries") or []) if e]
                if not entries:
                    raise RuntimeError("Η λίστα είναι άδεια.")
                info = entries[0]
                url = info.get("webpage_url") or info.get("url")
            dur = float(info.get("duration") or 0)
            if dur > MAX_SECONDS:
                raise RuntimeError("Το βίντεο είναι πάνω από 3 ώρες. Διάλεξε κάτι μικρότερο.")
            if info.get("is_live"):
                raise RuntimeError("Δεν γίνεται από ζωντανή μετάδοση. Περίμενε να τελειώσει.")
            ydl.download([url])
    except jobs.Cancelled:
        raise
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(_friendly(e)) from None
    files = [f for f in work.glob("src.*") if f.suffix not in (".part", ".ytdl", ".json")]
    if not files:
        raise RuntimeError("Δεν κατέβηκε ήχος από αυτό το link.")
    return files[0], (info.get("title") or "YouTube").strip()


def _trim(src: Path, dst: Path, start: float, end: float) -> Path:
    if not start and not end:
        return src
    args = ["-ss", str(start)] if start else []
    args += ["-i", str(src)]
    if end and end > start:
        args += ["-t", str(end - start)]
    audio.run_ffmpeg([*args, "-vn", "-c:a", "pcm_f32le", str(dst)])
    return dst


def _to_upload(path: Path, name: str) -> dict:
    fid = uuid.uuid4().hex[:12]
    dest = UPLOADS / f"{fid}{path.suffix.lower()}"
    shutil.move(str(path), dest)
    (UPLOADS / f"{fid}.json").write_text(json.dumps({"name": name, "time": time.time(), "source": "youtube"},
                                                    ensure_ascii=False), encoding="utf-8")
    return {"id": fid, "name": name, "size": dest.stat().st_size, "duration": round(audio.duration(dest), 1)}


def run_fetch(jid: str, p: dict):
    """target: upload (για Μετατροπή/Διαχωρισμό), dataset (εκπαίδευση), reference (δείγμα)."""
    from . import library

    target = p.get("target", "upload")
    work = UPLOADS / f"_yt_{jid}"
    try:
        src, title = download(jid, p["url"], work)
        jobs.update(jid, stage="Μετατροπή σε WAV…", progress=0.7)
        safe = library.safe_name(title)[:80] or "YouTube"
        start, end = float(p.get("start") or 0), float(p.get("end") or 0)
        if target == "reference":
            # το κόψιμο Από/Έως το κάνει το ίδιο το δείγμα
            wav = audio.to_wav(src, work / f"{safe}.wav", sr=44100, mono=False)
            up = _to_upload(wav, f"{safe}.wav")
            from . import references

            references.run_add(jid, {**p, "file": up["id"], "name": p.get("name") or safe})
            return
        cut = _trim(src, work / "cut.wav", start, end)
        if target == "dataset":
            from . import training

            wav = audio.to_wav(cut, work / f"{safe}.wav", sr=44100, mono=True)
            r = training.add_to_dataset(p["dataset"], [wav])
            jobs.update(jid, result={"dataset": r, "title": title})
            return
        wav = audio.to_wav(cut, work / f"{safe}.wav", sr=44100, mono=False)
        up = _to_upload(wav, f"{safe}.wav")
        jobs.update(jid, result={"upload": up, "title": title})
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- ρυθμίσεις
def status() -> dict:
    try:
        import yt_dlp

        ver = yt_dlp.version.__version__
    except Exception:  # noqa: BLE001
        ver = None
    return {"version": ver, "deno": bool(_deno()), "cookies": COOKIES.exists()}


def set_cookies(path: Path):
    txt = path.read_text(encoding="utf-8", errors="replace")
    if "youtube.com" not in txt and "google.com" not in txt:
        raise RuntimeError("Αυτό δεν μοιάζει με cookies.txt από το YouTube (Netscape format).")
    shutil.copy2(path, COOKIES)


def clear_cookies():
    COOKIES.unlink(missing_ok=True)


def run_update(jid: str, p: dict):
    from .xengines import _uv

    jobs.update(jid, stage="Ενημέρωση yt-dlp…")
    try:
        cmd = [_uv(), "pip", "install", "--python", sys.executable, "-U", "yt-dlp[default]", "yt-dlp-ejs", "deno"]
    except RuntimeError:
        cmd = [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]", "yt-dlp-ejs", "deno"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **audio._NOWIN)
    jobs.log(jid, (r.stdout or "") + (r.stderr or ""))
    if r.returncode != 0:
        raise RuntimeError("Η ενημέρωση απέτυχε. Δες τις λεπτομέρειες.")
    out = subprocess.run([sys.executable, "-c", "import yt_dlp;print(yt_dlp.version.__version__)"],
                         capture_output=True, text=True, **audio._NOWIN).stdout.strip()
    jobs.update(jid, result={"version": out}, stage=f"yt-dlp {out}. Κάνε επανεκκίνηση για να ισχύσει.")
