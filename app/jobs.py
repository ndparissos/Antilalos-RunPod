"""Ουρά εργασιών. Δύο «λωρίδες»: gpu (μετατροπές, διαχωρισμός, TTS) και train (εκπαίδευση),
ώστε μια μεγάλη εκπαίδευση να μη μπλοκάρει τις μετατροπές."""

import json
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .paths import DATA

_FILE = DATA / "jobs.json"
_lock = threading.RLock()
_jobs: dict[str, dict] = {}
_cancel: set[str] = set()
_procs: dict[str, object] = {}
_lanes = {"gpu": ThreadPoolExecutor(1, thread_name_prefix="gpu"),
          "train": ThreadPoolExecutor(1, thread_name_prefix="train"),
          "io": ThreadPoolExecutor(2, thread_name_prefix="io")}
_dirty = False


class Cancelled(Exception):
    pass


_local = threading.local()


class _ThreadTee:
    """Ό,τι τυπώνει η μηχανή (print/tqdm) μέσα σε μια εργασία, πάει και στο log της."""

    def __init__(self, stream):
        self._s = stream
        self._buf: dict[int, str] = {}

    def write(self, s):
        try:
            self._s.write(s)
        except Exception:  # noqa: BLE001
            pass
        jid = getattr(_local, "jid", None)
        if jid:
            tid = threading.get_ident()
            buf = self._buf.get(tid, "") + s
            parts = buf.replace("\r", "\n").split("\n")
            for line in parts[:-1]:
                log(jid, line)
            self._buf[tid] = parts[-1][-2000:]
        return len(s)

    def flush(self):
        try:
            self._s.flush()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self):
        return False

    def __getattr__(self, k):
        return getattr(self._s, k)


def install_tee():
    import sys

    if not isinstance(sys.stdout, _ThreadTee) and sys.stdout is not None:
        sys.stdout = _ThreadTee(sys.stdout)
    if not isinstance(sys.stderr, _ThreadTee) and sys.stderr is not None:
        sys.stderr = _ThreadTee(sys.stderr)


def _load():
    global _jobs
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
        for j in data:
            if j.get("status") in ("queued", "running"):
                j["status"], j["error"] = "error", "Η εφαρμογή έκλεισε πριν τελειώσει."
            _jobs[j["id"]] = j
    except (OSError, ValueError):
        pass


def save():
    global _dirty
    with _lock:
        if not _dirty:
            return
        items = sorted(_jobs.values(), key=lambda j: j["created"], reverse=True)[:300]
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_FILE)
        _dirty = False


def _saver():
    while True:
        time.sleep(2)
        try:
            save()
        except OSError:
            pass


_load()
threading.Thread(target=_saver, daemon=True).start()


def public(j: dict) -> dict:
    out = {k: v for k, v in j.items() if k != "log"}
    out["log"] = j.get("log", [])[-60:]
    return out


def update(jid: str, **kw):
    global _dirty
    with _lock:
        j = _jobs.get(jid)
        if j:
            j.update(kw)
            j["updated"] = time.time()
            _dirty = True


def log(jid: str, line: str):
    global _dirty
    line = line.rstrip()
    if not line:
        return
    with _lock:
        j = _jobs.get(jid)
        if j is not None:
            j.setdefault("log", []).append(line)
            if len(j["log"]) > 400:
                del j["log"][:100]
            j["updated"] = time.time()
            _dirty = True


def add_output(jid: str, path: Path, label: str):
    with _lock:
        j = _jobs.get(jid)
        if j is not None:
            rel = Path(path).resolve().relative_to(DATA).as_posix()
            j.setdefault("outputs", []).append({"label": label, "path": rel, "name": Path(path).name})
    update(jid)


def check(jid: str):
    if jid in _cancel:
        raise Cancelled()


def register_proc(jid: str, proc):
    _procs[jid] = proc


def submit(kind: str, title: str, fn, params: dict, lane: str = "gpu") -> dict:
    jid = uuid.uuid4().hex[:12]
    now = time.time()
    j = {"id": jid, "kind": kind, "title": title, "status": "queued", "stage": "Σε αναμονή…",
         "progress": None, "params": params, "outputs": [], "log": [], "error": None,
         "created": now, "updated": now, "started": None, "finished": None, "lane": lane}
    with _lock:
        _jobs[jid] = j
    update(jid)

    def run():
        if jid in _cancel:
            update(jid, status="cancelled", stage="Ακυρώθηκε", finished=time.time())
            return
        update(jid, status="running", started=time.time(), stage="Ξεκινάει…")
        _local.jid = jid
        try:
            fn(jid, params)
            update(jid, status="done", stage="Έτοιμο", progress=1.0, finished=time.time())
        except Cancelled:
            update(jid, status="cancelled", stage="Ακυρώθηκε", finished=time.time())
        except Exception as e:  # noqa: BLE001
            if jid in _cancel:
                update(jid, status="cancelled", stage="Ακυρώθηκε", finished=time.time())
            else:
                log(jid, traceback.format_exc())
                update(jid, status="error", error=str(e) or e.__class__.__name__, finished=time.time())
        finally:
            _local.jid = None
            _procs.pop(jid, None)

    _lanes[lane].submit(run)
    return public(j)


def cancel(jid: str) -> bool:
    _cancel.add(jid)
    p = _procs.get(jid)
    if p is not None:
        try:
            p.terminate()
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        j = _jobs.get(jid)
        if j and j["status"] == "queued":
            j["status"], j["stage"] = "cancelled", "Ακυρώθηκε"
    update(jid)
    return True


def get(jid: str) -> dict | None:
    with _lock:
        j = _jobs.get(jid)
        return public(j) if j else None


def listing(since: float = 0) -> list[dict]:
    with _lock:
        items = [public(j) for j in _jobs.values() if j["updated"] > since]
    return sorted(items, key=lambda j: j["created"], reverse=True)


def delete(jid: str):
    global _dirty
    with _lock:
        _jobs.pop(jid, None)
        _dirty = True


def busy(lane: str) -> bool:
    with _lock:
        return any(j["lane"] == lane and j["status"] in ("queued", "running") for j in _jobs.values())
