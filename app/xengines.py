"""Εξωτερικές μηχανές zero-shot: Seed-VC, Vevo2, SoulX-Singer.

Η καθεμία μπαίνει (με το κουμπί «Εγκατάσταση») στο δικό της Python περιβάλλον, μέσα στο
data/engines/<id>/ (στο RunPod: /workspace/antilalos/engines), γιατί θέλουν άλλες εκδόσεις
πακέτων από το RVC. Ο Αντίλαλος τις καλεί μέσω ενός μικρού worker (app/workers/*_worker.py)
που μένει φορτωμένος στην κάρτα όσο τις χρησιμοποιείς και κλείνει μόνος του όταν μείνει αδρανής.
"""

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

from . import jobs
from .paths import DATA, ROOT

ENGINES_DIR = DATA / "engines"
ENGINES_DIR.mkdir(parents=True, exist_ok=True)
WORKERS = ROOT / "app" / "workers"
TORCH = ["torch==2.7.1", "torchaudio==2.7.1"]
IDLE_SECONDS = 300
_NOWIN = {"creationflags": 0x08000000} if sys.platform == "win32" else {}

ENGINES = {
    "seedvc": {
        "name": "Seed-VC",
        "repo": "Plachtaa/seed-vc",
        "commit": "51383efd921027683c89e5348211d93ff12ac2a8",
        "worker": "seedvc_worker.py",
        "reqs": ["scipy==1.13.1", "librosa==0.10.2", "huggingface-hub>=0.28.1", "munch==4.0.0", "einops==0.8.0",
                 "descript-audio-codec==1.0.0", "pydub==0.25.1", "transformers==4.46.3", "soundfile==0.12.1",
                 "numpy==1.26.4", "hydra-core==1.3.2", "pyyaml", "python-dotenv", "accelerate"],
        "desc": "Μιμείται μια φωνή από δείγμα 5–30 δευτερολέπτων, χωρίς εκπαίδευση. Για ομιλία και τραγούδι.",
        "good_for": ["voice", "song", "live"],
        "size": "~6 GB", "vram": "4 GB+",
        "license": "GPL-3.0",
    },
    "vevo2": {
        "name": "Vevo2",
        "repo": "open-mmlab/Amphion",
        "commit": "26f6883110181f1dbfe95c70a7c7dbaf4de5f42a",
        "worker": "vevo2_worker.py",
        "extra_torch": ["torchvision==0.22.1"],
        "reqs": ["accelerate", "safetensors", "librosa==0.10.2", "ipython", "openai-whisper", "praat-parselmouth",
                 "torchcrepe", "transformers==4.46.3", "huggingface-hub>=0.28.1", "pyyaml", "json5", "einops",
                 "numpy<2", "soundfile", "pyworld", "setuptools<81", "ruamel.yaml", "six"],
        "desc": "Το πιο «πλήρες» μοντέλο (Amphion). Δύο λειτουργίες: «Μόνο χροιά» κρατά ύφος, ρυθμό και προφορά και "
                "αλλάζει μόνο τη φωνή· «Πλήρες» παίρνει από το δείγμα και ύφος/προφορά (γλωσσικό μοντέλο, θέλει 12 GB+). "
                "Ομιλία και τραγούδι.",
        "good_for": ["voice", "song"],
        "size": "~9 GB (+1.5 GB για το πλήρες)", "vram": "χροιά: 6 GB+ · πλήρες: 12 GB+",
        "license": "Κώδικας MIT · μοντέλα CC BY-NC-ND 4.0 (μόνο μη εμπορική χρήση)",
    },
    "soulx": {
        "name": "SoulX-Singer",
        "repo": "Soul-AILab/SoulX-Singer",
        "commit": "81aeb3ae772c70093c3de74dc23c92d983801ae4",
        "worker": "soulx_worker.py",
        "reqs": ["librosa==0.11.0", "soundfile", "omegaconf==2.3.0", "einops==0.8.2", "transformers==4.41.2",
                 "rotary_embedding_torch==0.8.9", "beartype==0.22.9", "loralib==0.1.2", "ml_collections==1.1.0",
                 "scipy==1.15.3", "numpy<2", "huggingface-hub>=0.20.0", "accelerate==1.11.0", "pyworld>=0.3.5",
                 "praat-parselmouth==0.4.7"],
        "desc": "Ειδικό για τραγούδι: μετατρέπει φωνή τραγουδιού στο ηχόχρωμα του δείγματος. "
                "Εκπαιδευμένο κυρίως σε κινέζικα και αγγλικά.",
        "good_for": ["song"],
        "size": "~7 GB", "vram": "4 GB+",
        "license": "Apache-2.0",
    },
    "meanvc2": {
        "name": "MeanVC2",
        "repo": "ASLP-lab/MeanVC2",
        "commit": "13acf84c1bf135ea5edad9c245b345289b06b33e",
        "worker": "meanvc2_worker.py",
        "reqs": ["einops==0.8.0", "x-transformers==2.2.11", "safetensors", "soundfile", "librosa==0.10.2", "soxr",
                 "numpy==1.26.4", "scipy", "huggingface-hub>=0.25", "s3prl==0.4.18", "omegaconf", "requests",
                 "gdown"],
        "desc": "Φτιαγμένο για live: πολύ μικρή καθυστέρηση (γύρω στα 110–200 ms) και τρέχει ακόμα και χωρίς κάρτα. "
                "Μιμείται φωνή από δείγμα. Μόνο ομιλία, ήχος 16 kHz.",
        "good_for": ["voice", "live"],
        "size": "~6 GB", "vram": "2 GB+ ή επεξεργαστής",
        "license": "Apache-2.0",
    },
}


def _edir(eid: str) -> Path:
    if eid not in ENGINES:
        raise ValueError("Άγνωστη μηχανή.")
    return ENGINES_DIR / eid


def _py(eid: str) -> Path:
    v = _edir(eid) / "venv"
    return v / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def installed(eid: str) -> bool:
    return (_edir(eid) / "installed.json").exists() and _py(eid).exists()


def status() -> list[dict]:
    out = []
    for eid, e in ENGINES.items():
        info = {}
        try:
            info = json.loads((_edir(eid) / "installed.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        busy = any(j["kind"] == "engine-install" and j["params"].get("engine") == eid and j["status"] in ("queued", "running")
                   for j in jobs.listing())
        out.append({"id": eid, "name": e["name"], "desc": e["desc"], "good_for": e["good_for"], "size": e["size"],
                    "vram": e["vram"], "license": e["license"], "repo": e["repo"], "installed": installed(eid),
                    "installing": busy, "loaded": eid in _workers and _workers[eid].alive(),
                    "outdated": bool(info) and info.get("commit") != e["commit"], "installed_at": info.get("time")})
    return out


# ------------------------------------------------------------------ εγκατάσταση
def _uv() -> str:
    for c in (ROOT / "tools" / "uv.exe", ROOT / "tools" / "uv"):
        if c.exists():
            return str(c)
    found = shutil.which("uv")
    if found:
        return found
    raise RuntimeError("Λείπει το uv (το εργαλείο εγκατάστασης). Ξανάνοιξε το start.bat.")


def _uv_env() -> dict:
    env = dict(os.environ)
    env["UV_CACHE_DIR"] = str(ENGINES_DIR / ".uv-cache")
    env["UV_PYTHON_INSTALL_DIR"] = str(ENGINES_DIR / ".python")
    env["UV_LINK_MODE"] = "copy"
    env.pop("VIRTUAL_ENV", None)
    return env


def _run(jid: str, cmd: list, stage: str):
    jobs.update(jid, stage=stage)
    jobs.log(jid, "▶ " + stage)
    p = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", env=_uv_env(), **_NOWIN)
    jobs.register_proc(jid, p)
    for line in p.stdout:
        jobs.log(jid, line)
    p.wait()
    jobs.check(jid)
    if p.returncode != 0:
        raise RuntimeError(f"Απέτυχε: {stage}. Δες τις λεπτομέρειες.")


def _download_source(jid: str, e: dict, dst: Path):
    import requests

    local = os.environ.get(f"ANTILALOS_SRC_{e['repo'].split('/')[1].upper().replace('-', '_')}")
    if dst.exists():
        shutil.rmtree(dst)
    if local:                                   # για δοκιμές: κώδικας από τοπικό φάκελο
        shutil.copytree(local, dst, ignore=shutil.ignore_patterns(".git"))
        return
    url = f"https://codeload.github.com/{e['repo']}/zip/{e['commit']}"
    tmp = dst.parent / "src.zip"
    jobs.update(jid, stage=f"Κατέβασμα κώδικα {e['name']}…")
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        done = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                jobs.check(jid)
                f.write(chunk)
                done += len(chunk)
                if done % (20 << 20) < (1 << 20):
                    jobs.update(jid, stage=f"Κατέβασμα κώδικα {e['name']}… {done >> 20} MB")
    with zipfile.ZipFile(tmp) as z:
        top = z.namelist()[0].split("/")[0]
        z.extractall(dst.parent / "_unz")
    (dst.parent / "_unz" / top).rename(dst)
    shutil.rmtree(dst.parent / "_unz", ignore_errors=True)
    tmp.unlink(missing_ok=True)


def run_install(jid: str, p: dict):
    from .engine import gpu_info

    eid = p["engine"]
    e = ENGINES[eid]
    d = _edir(eid)
    d.mkdir(parents=True, exist_ok=True)
    stop(eid)
    (d / "installed.json").unlink(missing_ok=True)
    jobs.update(jid, progress=0.02)
    _download_source(jid, e, d / "src")
    jobs.update(jid, progress=0.1)
    uv = _uv()
    if not _py(eid).exists():
        _run(jid, [uv, "venv", d / "venv", "--python", "3.10", "--quiet"], "Python 3.10 για τη μηχανή")
    cuda = gpu_info()["device"] == "cuda"
    index = "https://download.pytorch.org/whl/cu128" if cuda else "https://download.pytorch.org/whl/cpu"
    pkgs = TORCH + e.get("extra_torch", []) + e["reqs"]
    jobs.update(jid, progress=0.15)
    _run(jid, [uv, "pip", "install", "--python", _py(eid), *pkgs, "--extra-index-url", index,
               "--index-strategy", "unsafe-best-match"], "Πακέτα και PyTorch (μερικά GB την πρώτη φορά)")
    jobs.update(jid, progress=0.6, stage="Κατέβασμα μοντέλων…")
    w = worker(eid)
    w.call("prepare", {}, jid)
    (d / "installed.json").write_text(json.dumps({"commit": e["commit"], "time": time.time()}), encoding="utf-8")
    stop(eid)


def uninstall(eid: str):
    stop(eid)
    d = _edir(eid)
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ workers
class Worker:
    def __init__(self, eid: str):
        self.eid = eid
        self.proc = None
        self.q: queue.Queue = queue.Queue()
        self.jid = None
        self.last = time.time()
        self.lock = threading.Lock()
        self.seq = 0
        self.pinned = False          # το χρησιμοποιεί το live: δεν το σκοτώνει κανείς

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.alive():
            return
        d = _edir(self.eid)
        env = dict(os.environ)
        env.update({
            "HF_HOME": str(ENGINES_DIR / ".hf"), "XDG_CACHE_HOME": str(ENGINES_DIR / ".cache"),
            "TORCH_HOME": str(ENGINES_DIR / ".torch"), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(d / "src"), "ANTILALOS_VEVO2_CKPT": str(d / "ckpts"),
            "HF_HUB_DISABLE_TELEMETRY": "1", "TOKENIZERS_PARALLELISM": "false",
        })
        env.pop("VIRTUAL_ENV", None)
        for k in ("HF_HOME", "XDG_CACHE_HOME", "TORCH_HOME"):
            Path(env[k]).mkdir(parents=True, exist_ok=True)
        self.q = queue.Queue()
        self.proc = subprocess.Popen([str(_py(self.eid)), str(WORKERS / ENGINES[self.eid]["worker"])], cwd=str(d / "src"),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", errors="replace", env=env, bufsize=1, **_NOWIN)
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        msg = self._get(120)
        if not msg or msg.get("event") != "hello":
            self.kill()
            raise RuntimeError(f"Η μηχανή {ENGINES[self.eid]['name']} δεν ξεκίνησε. Δες τις λεπτομέρειες ή ξαναεγκατάστησέ τη.")

    def _read_out(self):
        p = self.proc
        for line in p.stdout:
            try:
                self.q.put(json.loads(line))
            except ValueError:
                pass
        self.q.put(None)

    def _read_err(self):
        p = self.proc
        for line in p.stderr:
            line = line.rstrip()
            if not line:
                continue
            if self.jid:
                for part in line.replace("\r", "\n").split("\n"):
                    if part.strip():
                        jobs.log(self.jid, part)
            else:
                print(f"[{self.eid}] {line}", file=sys.__stderr__)

    def _get(self, timeout):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return {}

    def call(self, cmd: str, params: dict, jid: str | None = None, on_progress=None) -> dict:
        with self.lock:
            self.start()
            self.jid = jid
            self.seq += 1
            rid = self.seq
            try:
                self.proc.stdin.write(json.dumps({"id": rid, "cmd": cmd, **params}, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
                while True:
                    if jid:
                        try:
                            jobs.check(jid)
                        except jobs.Cancelled:
                            self.kill()
                            raise
                    msg = self._get(0.5)
                    if msg is None:
                        raise RuntimeError(f"Η μηχανή {ENGINES[self.eid]['name']} σταμάτησε απότομα "
                                           "(μάλλον δεν έφτασε η μνήμη). Δες τις λεπτομέρειες.")
                    if not msg or msg.get("id") != rid:
                        continue
                    ev = msg.get("event")
                    if ev == "progress":
                        if jid and msg.get("stage"):
                            jobs.update(jid, stage=msg["stage"])
                        if on_progress:
                            on_progress(msg)
                    elif ev == "done":
                        return msg.get("result") or {}
                    elif ev == "error":
                        raise RuntimeError(msg.get("message") or "Σφάλμα μηχανής.")
            finally:
                self.jid = None
                self.last = time.time()

    def kill(self):
        p = self.proc
        self.proc = None
        if p is not None and p.poll() is None:
            try:
                p.stdin.write(json.dumps({"id": 0, "cmd": "quit"}) + "\n")
                p.stdin.flush()
                p.wait(3)
            except Exception:  # noqa: BLE001
                pass
            if p.poll() is None:
                p.kill()


_workers: dict[str, Worker] = {}
_wlock = threading.Lock()


def worker(eid: str) -> Worker:
    with _wlock:
        for other, w in list(_workers.items()):      # μία μηχανή στην κάρτα κάθε φορά
            if other != eid and w.alive() and not w.lock.locked() and not w.pinned:
                w.kill()
        if eid not in _workers:
            _workers[eid] = Worker(eid)
        return _workers[eid]


def stop(eid: str):
    w = _workers.get(eid)
    if w:
        w.kill()


def unload_all():
    for w in list(_workers.values()):
        if not w.lock.locked() and not w.pinned:
            w.kill()


def _idle_reaper():
    while True:
        time.sleep(30)
        for w in list(_workers.values()):
            if w.alive() and not w.lock.locked() and not w.pinned and time.time() - w.last > IDLE_SECONDS:
                w.kill()


threading.Thread(target=_idle_reaper, daemon=True).start()


def convert(eid: str, src: Path, ref: Path, out: Path, o: dict, jid: str | None, singing: bool) -> Path:
    w = _workers.get(eid)
    if w is not None and w.pinned:
        raise RuntimeError(f"Το {ENGINES[eid]['name']} το χρησιμοποιεί αυτή τη στιγμή το Live. Σταμάτα πρώτα το Live.")
    if not installed(eid):
        raise RuntimeError(f"Η μηχανή {ENGINES[eid]['name']} δεν είναι εγκατεστημένη. Πήγαινε στις «Μηχανές».")
    from .engine import free_memory

    free_memory()
    params = {"source": str(src), "reference": str(ref), "output": str(out), "singing": singing,
              "pitch": int(o.get("pitch", 0)), "auto_pitch": bool(o.get("auto_pitch", True))}
    for k in ("steps", "cfg", "ref_seconds", "length_adjust", "mode", "keep_prosody", "language", "temperature"):
        if o.get(k) not in (None, ""):
            params[k] = o[k]
    if eid == "seedvc" and o.get("use_ft", True):     # fine-tuned μοντέλα του δείγματος, αν υπάρχουν
        from .seedvc_ft import ft_paths

        for kind in ("voice", "sing"):
            fp = ft_paths(Path(ref).parent, kind)
            if fp:
                params[f"ft_{kind}"] = list(fp)
    worker(eid).call("convert", params, jid)
    if not out.exists():
        raise RuntimeError("Η μηχανή δεν έβγαλε αρχείο.")
    return out


_ = ROOT
