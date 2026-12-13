"""Κοινά για τους workers των εξωτερικών μηχανών (Seed-VC, Vevo2, SoulX-Singer).

Τρέχουν στο δικό τους Python περιβάλλον (venv της μηχανής) και μιλάνε με τον Αντίλαλο με
γραμμές JSON: εντολές από το stdin, απαντήσεις στο stdout. Ό,τι άλλο τυπώνεται πάει στο stderr (log).
"""

import json
import os
import sys
import traceback

import numpy as np


def serve(handlers: dict):
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)                       # τα print των βιβλιοθηκών -> stderr
    sys.stdout = sys.stderr

    def send(**kw):
        proto.write(json.dumps(kw, ensure_ascii=False) + "\n")
        proto.flush()

    send(event="hello", pid=os.getpid())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        rid = req.get("id")
        if req.get("cmd") == "quit":
            send(id=rid, event="done", result={})
            break
        try:
            fn = handlers[req["cmd"]]
            res = fn(req, lambda **p: send(id=rid, event="progress", **p))
            send(id=rid, event="done", result=res or {})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            msg = f"{e.__class__.__name__}: {e}"
            low = str(e).lower()
            if any(k in low for k in ("huggingface.co", "connectionerror", "max retries", "proxyerror", "name resolution")):
                msg = "Δεν κατέβηκαν τα μοντέλα της μηχανής: έλεγξε τη σύνδεση στο internet και ξαναδοκίμασε."
            if "out of memory" in low:
                msg = "Δεν φτάνει η μνήμη της κάρτας (VRAM). Δοκίμασε μικρότερο δείγμα ή μικρότερο αρχείο."
            send(id=rid, event="error", message=msg)
        finally:
            if req.get("cmd") in ("rt_process", "rt_config", "ping"):
                continue                # στο live κάθε μπλοκ μετράει: όχι empty_cache
            try:
                import torch

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass


def device():
    import torch

    return "cuda" if torch.cuda.is_available() else ("mps" if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available() else "cpu")


def vram_gb() -> float:
    import torch

    if torch.cuda.is_available():
        return torch.cuda.get_device_properties(0).total_memory / 1024**3
    return 0.0


def split_points(y: np.ndarray, sr: int, max_sec: float = 25.0, search_sec: float = 4.0) -> list[tuple[int, int]]:
    """Κόβει μεγάλο ήχο σε κομμάτια έως max_sec, στο πιο ήσυχο σημείο κοντά στο όριο."""
    n = len(y)
    max_len, search = int(max_sec * sr), int(search_sec * sr)
    if n <= max_len:
        return [(0, n)]
    hop = max(1, sr // 100)
    out, start = [], 0
    while n - start > max_len:
        lo, hi = start + max_len - search, start + max_len
        seg = y[lo:hi]
        frames = len(seg) // hop
        if frames > 0:
            rms = np.sqrt((seg[: frames * hop].reshape(frames, hop) ** 2).mean(axis=1))
            cut = lo + int(np.argmin(rms)) * hop
        else:
            cut = hi
        out.append((start, cut))
        start = cut
    out.append((start, n))
    return out


def join(chunks: list[np.ndarray], sr: int, fade_sec: float = 0.03) -> np.ndarray:
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    f = int(fade_sec * sr)
    out = chunks[0].astype(np.float32)
    for c in chunks[1:]:
        c = c.astype(np.float32)
        k = min(f, len(out), len(c))
        if k > 0:
            ramp = np.linspace(0, 1, k, dtype=np.float32)
            out[-k:] = out[-k:] * (1 - ramp) + c[:k] * ramp
            c = c[k:]
        out = np.concatenate([out, c])
    return out
