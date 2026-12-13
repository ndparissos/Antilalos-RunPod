"""Live μετατροπή φωνής.

1) Browser: το μικρόφωνο του browser στέλνει μπλοκ 48 kHz float32 μέσω WebSocket, ο server τα
   μετατρέπει και τα στέλνει πίσω. Δουλεύει τοπικά ΚΑΙ στο RunPod.
2) Συσκευές (μόνο τοπικά): ο server ανοίγει απευθείας είσοδο/έξοδο ήχου των Windows
   (π.χ. μικρόφωνο -> VB-Cable για Discord/OBS), όπως το realtime GUI του RVC.
"""

import asyncio
import json
from pathlib import Path
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect

from . import library
from .paths import IS_LOCAL, RECORDINGS

SR = 48000
_exec = ThreadPoolExecutor(1, thread_name_prefix="live")
_state = {"mode": None, "since": None, "model": None, "latency": 0.0, "volume": 0.0, "recording": None,
          "error": None, "loading": False, "engine": None}
_lock = threading.Lock()

# ρυθμίσεις που αλλάζουν ανά μπλοκ, χωρίς επαναφόρτωση
FAST = ("f0_up_key", "index_rate", "protect", "volume_envelope", "autotune", "autotune_strength",
        "proposed_pitch", "proposed_pitch_threshold", "input_audio_gain", "output_audio_gain")


def status() -> dict:
    with _lock:
        s = dict(_state)
    if _dev.get("seed") is not None:
        sd_ = _dev["seed"]
        s["ready"] = True
        s["latency"], s["volume"] = sd_.get("ms", 0.0), sd_.get("vol", 0.0)
    if _dev["cb"] is not None:
        a = _dev["cb"].audio
        s["latency"] = float(getattr(a, "latency", 0) or 0)
        s["volume"] = float(getattr(a, "volume", 0) or 0)
        s["ready"] = bool(_dev["cb"].vc.ready)
    return s


def _params(model: dict, p: dict) -> dict:
    chunk_ms = int(p.get("chunk_ms", 250))
    return {
        "block_frame": int(round(max(40, min(1000, chunk_ms)) * SR / 1000)),
        "automatic_block_size": bool(p.get("automatic_block_size", False)),
        "cross_fade_overlap_size": float(p.get("cross_fade_overlap_size", 0.1)),
        "extra_convert_size": float(p.get("extra_convert_size", 0.5)),
        "model_path": model["pth"],
        "index_path": model["index"] or "",
        "f0_method": p.get("f0_method", "rmvpe"),
        "embedder_model": p.get("embedder_model") or model["info"].get("embedder") or "contentvec",
        "embedder_model_custom": None,
        "silent_threshold": int(p.get("silent_threshold", -60)),
        "vad_enabled": bool(p.get("vad_enabled", True)),
        "vad_sensitivity": int(p.get("vad_sensitivity", 1)),
        "sid": int(p.get("sid", 0)),
        "input_audio_gain": float(p.get("input_audio_gain", 100)),
        "output_audio_gain": float(p.get("output_audio_gain", 100)),
        "f0_up_key": int(p.get("f0_up_key", 0)),
        "index_rate": float(p.get("index_rate", 0.5)),
        "protect": float(p.get("protect", 0.33)),
        "volume_envelope": float(p.get("volume_envelope", 1.0)),
        "autotune": bool(p.get("autotune", False)),
        "autotune_strength": float(p.get("autotune_strength", 1.0)),
        "proposed_pitch": bool(p.get("proposed_pitch", False)),
        "proposed_pitch_threshold": float(p.get("proposed_pitch_threshold", 155)),
        "formant_shifting": bool(p.get("formant_shifting", False)),
        "formant_qfrency": float(p.get("formant_qfrency", 1.0)),
        "formant_timbre": float(p.get("formant_timbre", 1.0)),
    }


def _fix_embedder(pr: dict) -> dict:
    from .engine import embedder_args

    pr["embedder_model"], pr["embedder_model_custom"] = embedder_args(pr["embedder_model"])
    return pr


def _req_kwargs(pr: dict) -> dict:
    return dict(f0_up_key=pr["f0_up_key"], index_rate=pr["index_rate"], protect=pr["protect"],
                volume_envelope=pr["volume_envelope"], f0_autotune=pr["autotune"],
                f0_autotune_strength=pr["autotune_strength"], proposed_pitch=pr["proposed_pitch"],
                proposed_pitch_threshold=pr["proposed_pitch_threshold"])


def _set(**kw):
    with _lock:
        _state.update(kw)


# =============================================================== Seed-VC live
SEED_KEYS = ("steps", "cfg", "max_prompt", "silent_threshold")


def _seed_params(p: dict) -> dict:
    return {
        "chunk": p.get("mv_chunk", "120ms"),
        "block_time": max(0.08, min(1.0, float(p.get("seed_block_ms", 180)) / 1000)),
        "crossfade": float(p.get("seed_crossfade", 0.04)),
        "extra_ce": float(p.get("seed_extra_ce", 2.5)),
        "extra_dit": float(p.get("seed_extra_dit", 0.5)),
        "extra_right": float(p.get("seed_extra_right", 0.02)),
        "steps": int(p.get("steps", 10)),
        "cfg": float(p.get("cfg", 0.7)),
        "max_prompt": float(p.get("max_prompt", 3.0)),
        "silent_threshold": float(p.get("silent_threshold", -60)),
        "fp16": bool(p.get("fp16", True)),
    }


LIVE_ENGINES = ("seedvc", "meanvc2")


class SeedLive:
    """Live με μηχανή zero-shot (Seed-VC, MeanVC2): κάθε μπλοκ πάει στον worker της μηχανής."""

    def __init__(self, ref_id: str, p: dict, samplerate: int = SR, eid: str = "seedvc"):
        from . import references, xengines

        if eid not in LIVE_ENGINES:
            raise RuntimeError("Αυτή η μηχανή δεν κάνει live.")
        self.eid, self.ename = eid, xengines.ENGINES[eid]["name"]
        if not xengines.installed(eid):
            raise RuntimeError(f"Το {self.ename} δεν είναι εγκατεστημένο. Πήγαινε στις «Μηχανές» και πάτα «Εγκατάσταση».")
        ref = references.get(ref_id)
        self.ref_name = ref["name"]
        self.p = _seed_params(p)
        self.gain_in = float(p.get("input_audio_gain", 100)) / 100
        self.gain_out = float(p.get("output_audio_gain", 100)) / 100
        from .engine import free_memory

        free_memory()
        self.w = xengines.worker(eid)
        self.w.pinned = True
        extra = {}
        if eid == "seedvc" and p.get("use_ft", True):
            from .seedvc_ft import ft_paths

            fp = ft_paths(Path(ref["path"]).parent, "live")
            if fp:
                extra["ft"] = list(fp)
        self.finetuned = bool(extra)
        try:
            r = self.w.call("rt_start", {**self.p, **extra, "reference": ref["path"], "samplerate": samplerate})
        except Exception:
            self.w.pinned = False
            raise
        self.block_frame = int(r["block_frame"])
        self.warmup_ms = float(r["warmup_ms"])
        self.device = r.get("device", "")
        self.sr = samplerate
        self.soundfile = None
        self.rec_lock = threading.Lock()

    def process(self, x: np.ndarray):
        import base64

        x = (np.asarray(x, dtype=np.float32) * self.gain_in).astype(np.float32)
        r = self.w.call("rt_process", {"audio": base64.b64encode(x.tobytes()).decode()})
        y = np.frombuffer(base64.b64decode(r["audio"]), dtype=np.float32) * self.gain_out
        y = y.astype(np.float32)
        with self.rec_lock:
            if self.soundfile is not None:
                self.soundfile.write(y)
        return y, float(r.get("vol", 0)), float(r.get("ms", 0))

    def config(self, changes: dict):
        from . import references

        c = {}
        for k in SEED_KEYS:
            if k in changes:
                c[k] = changes[k]
                self.p[k] = type(self.p[k])(changes[k])
        if "input_audio_gain" in changes:
            self.gain_in = float(changes["input_audio_gain"]) / 100
        if "output_audio_gain" in changes:
            self.gain_out = float(changes["output_audio_gain"]) / 100
        if changes.get("reference"):
            ref = references.get(changes["reference"])
            if self.eid == "seedvc":
                from .seedvc_ft import ft_paths

                if bool(ft_paths(Path(ref["path"]).parent, "live")) or self.finetuned:
                    raise RuntimeError("Αυτό το δείγμα έχει (ή είχε) εκπαιδευμένο μοντέλο: σταμάτα και ξεκίνα ξανά το live.")
            c["reference"] = ref["path"]
            self.ref_name = ref["name"]
            _set(model=f"{ref['name']} ({self.ename})")
        if c:
            self.w.call("rt_config", c)

    def record(self, on: bool):
        import soundfile as sf

        with self.rec_lock:
            if on:
                path = RECORDINGS / f"live_{time.strftime('%Y%m%d_%H%M%S')}.wav"
                self.soundfile = sf.SoundFile(str(path), "w", samplerate=self.sr, channels=1)
                return path.name
            if self.soundfile is not None:
                self.soundfile.close()
            self.soundfile = None
            return None

    def close(self):
        try:
            self.record(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.w.call("rt_stop", {})
        except Exception:  # noqa: BLE001
            pass
        self.w.pinned = False


async def _seed_browser(ws: WebSocket, init: dict, loop):
    eid = init["engine"]
    await ws.send_text(json.dumps({"type": "status", "message": "Φόρτωση της μηχανής για live (η πρώτη φορά αργεί)…"}))
    sl = await loop.run_in_executor(_exec, lambda: SeedLive(init["reference"], init, eid=eid))
    _set(model=f"{sl.ref_name} ({sl.ename})", loading=False, latency=sl.warmup_ms, engine=eid)
    try:
        await ws.send_text(json.dumps({"type": "ready", "block_frame": sl.block_frame, "warmup_ms": round(sl.warmup_ms, 1),
                                       "device": sl.device, "engine": eid}))
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("text") is not None:
                data = json.loads(msg["text"])
                t = data.get("type")
                if t == "config":
                    try:
                        await loop.run_in_executor(_exec, sl.config, data.get("changes") or {})
                        reply = {"type": "config_applied", "block_frame": sl.block_frame}
                    except RuntimeError as e:
                        reply = {"type": "status", "message": str(e)}
                elif t in ("record_start", "record_stop"):
                    name = sl.record(t == "record_start")
                    prev = _state.get("recording")
                    _set(recording=name)
                    reply = {"type": "recording", "on": t == "record_start", "file": name or prev}
                else:
                    reply = {"type": "noop"}
                await ws.send_text(json.dumps(reply))
                continue
            raw = msg.get("bytes")
            if not raw:
                continue
            arr = np.frombuffer(raw, dtype=np.float32)
            out, vol, ms = await loop.run_in_executor(_exec, sl.process, arr)
            _set(latency=ms, volume=vol)
            await ws.send_text(json.dumps({"type": "stats", "ms": round(ms, 1), "vol": round(vol, 4)}))
            await ws.send_bytes(out.tobytes())
    finally:
        await loop.run_in_executor(_exec, sl.close)


# =============================================================== browser
async def browser_session(ws: WebSocket):
    await ws.accept()
    with _lock:
        busy = _state["mode"] is not None
    if busy:
        await ws.send_text(json.dumps({"type": "error", "message": "Τρέχει ήδη live (σε άλλη καρτέλα ή στις συσκευές). Σταμάτησέ το πρώτα."}))
        await ws.close()
        return
    _set(mode="browser", since=time.time(), loading=True, error=None, recording=None)
    loop = asyncio.get_running_loop()
    vc = None
    try:
        init = json.loads(await ws.receive_text())
        if init.get("engine") in LIVE_ENGINES:
            await _seed_browser(ws, init, loop)
            return
        _set(engine="rvc")
        model = library.get(init["model"])
        params = _fix_embedder(_params(model, init))
        from . import engine as _eng, xengines

        if 0 < _eng.vram_gb() < 16:
            xengines.unload_all()       # το live θέλει την κάρτα ελεύθερη
        _set(model=model["name"])
        await ws.send_text(json.dumps({"type": "status", "message": f"Φόρτωση της φωνής «{model['name']}» στην κάρτα…"}))

        def load():
            from rvc.realtime.core import VoiceChanger
            from rvc.realtime.utils.chunks import automatic_block_frame

            v = VoiceChanger(block_frame=params["block_frame"], cross_fade_overlap_size=params["cross_fade_overlap_size"],
                             extra_convert_size=params["extra_convert_size"], model_path=params["model_path"],
                             index_path=params["index_path"], f0_method=params["f0_method"],
                             embedder_model=params["embedder_model"], embedder_model_custom=params["embedder_model_custom"],
                             silent_threshold=params["silent_threshold"], vad_enabled=params["vad_enabled"],
                             vad_sensitivity=params["vad_sensitivity"], vad_frame_ms=30, sid=params["sid"],
                             formant_shifting=params["formant_shifting"], formant_qfrency=params["formant_qfrency"],
                             formant_timbre=params["formant_timbre"])
            ms = v.warmup(**_req_kwargs(params))
            if params["automatic_block_size"]:
                for _ in range(3):
                    need = automatic_block_frame(ms, SR)
                    if need <= v.block_frame:
                        break
                    v.block_frame = need
                    v.vc_model.realloc(need, v.extra_frame, v.crossfade_frame, v.sola_search_frame)
                    v.generate_strength()
                    ms = v.warmup(**_req_kwargs(params))
            v.last_processing_ms = ms
            params["block_frame"] = v.block_frame
            return v, ms

        vc, warm = await loop.run_in_executor(_exec, load)
        _set(loading=False, latency=warm)
        await ws.send_text(json.dumps({"type": "ready", "block_frame": vc.block_frame, "warmup_ms": round(warm, 1),
                                       "device": str(vc.device)}))

        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("text") is not None:
                data = json.loads(msg["text"])
                reply = await loop.run_in_executor(_exec, _browser_command, vc, params, data)
                await ws.send_text(json.dumps(reply))
                continue
            raw = msg.get("bytes")
            if not raw:
                continue
            arr = np.frombuffer(raw, dtype=np.float32)
            bf = vc.block_frame
            if arr.size != bf:
                arr = np.pad(arr, (0, bf - arr.size)) if arr.size < bf else arr[:bf]
            arr = (arr * (params["input_audio_gain"] / 100.0)).astype(np.float32)
            out, vol, perf = await loop.run_in_executor(_exec, lambda: vc.on_request(arr, **_req_kwargs(params)))
            out = (np.asarray(out, dtype=np.float32) * (params["output_audio_gain"] / 100.0)).astype(np.float32)
            _set(latency=perf[1], volume=float(vol))
            await ws.send_text(json.dumps({"type": "stats", "ms": round(perf[1], 1), "vol": round(float(vol), 4)}))
            await ws.send_bytes(out.tobytes())
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        _set(error=str(e))
        try:
            await ws.send_text(json.dumps({"type": "error", "message": str(e)}))
        except Exception:  # noqa: BLE001
            pass
    finally:
        if vc is not None:
            def close():
                try:
                    if vc.soundfile is not None:
                        vc.soundfile.close()
                except Exception:  # noqa: BLE001
                    pass
                vc.vc_model = None
                import gc

                import torch

                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

            await loop.run_in_executor(_exec, close)
        _set(mode=None, loading=False, model=None, recording=None, engine=None)
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


def _browser_command(vc, params: dict, data: dict) -> dict:
    t = data.get("type")
    if t == "config":
        changes = {k: v for k, v in (data.get("changes") or {}).items() if k in params or k == "model"}
        if "model" in changes:
            m = library.get(changes.pop("model"))
            changes["model_path"], changes["index_path"] = m["pth"], m["index"] or ""
            _set(model=m["name"])
        if "chunk_ms" in data.get("changes", {}):
            changes["block_frame"] = int(round(float(data["changes"]["chunk_ms"]) * SR / 1000))
        fast = {k: v for k, v in changes.items() if k in FAST}
        slow = {k: v for k, v in changes.items() if k not in FAST}
        for k, v in fast.items():
            params[k] = type(params[k])(v)
        if slow:
            from rvc.realtime.configuration import apply_config_update

            new = apply_config_update(vc, params, {"changes": slow})
            params.update({k: new[k] for k in params if k in new})
        return {"type": "config_applied", "block_frame": vc.block_frame}
    if t == "record_start":
        path = RECORDINGS / f"live_{time.strftime('%Y%m%d_%H%M%S')}.wav"
        vc.record_audio, vc.record_audio_path, vc.export_format = True, str(path), "WAV"
        vc.setup_soundfile_record()
        _set(recording=path.name)
        return {"type": "recording", "on": True, "file": path.name}
    if t == "record_stop":
        name = None
        if vc.soundfile is not None:
            vc.soundfile.close()
            name = _state.get("recording")
        vc.record_audio, vc.soundfile = False, None
        _set(recording=None)
        return {"type": "recording", "on": False, "file": name}
    return {"type": "noop"}


# =============================================================== συσκευές (τοπικά)
_dev = {"cb": None, "params": None, "seed": None}


def devices() -> dict:
    if not IS_LOCAL:
        return {"inputs": [], "outputs": [], "available": False}
    from rvc.realtime.audio import list_audio_device

    ins, outs = list_audio_device()

    def fmt(d):
        return {"id": d.index, "name": d.name, "api": d.host_api, "sr": int(d.default_samplerate)}

    return {"inputs": [fmt(d) for d in ins], "outputs": [fmt(d) for d in outs], "available": True}


def device_start(p: dict) -> dict:
    if not IS_LOCAL:
        raise RuntimeError("Οι συσκευές ήχου υπάρχουν μόνο στην τοπική έκδοση.")
    with _lock:
        if _state["mode"] is not None:
            raise RuntimeError("Τρέχει ήδη live. Σταμάτησέ το πρώτα.")
        _state.update(mode="devices", since=time.time(), loading=True, error=None)
    if p.get("engine") in LIVE_ENGINES:
        try:
            return _seed_device_start(p)
        except Exception as e:
            device_stop()
            _set(error=str(e))
            raise
    try:
        from rvc.realtime.audio import resolve_sample_rate
        from rvc.realtime.callbacks import AudioCallbacks

        _set(engine="rvc")
        model = library.get(p["model"])
        pr = _fix_embedder(_params(model, p))
        in_id, out_id = int(p["input_device"]), int(p["output_device"])
        mon = p.get("monitor_device")
        mon_id = int(mon) if mon not in (None, "", "none") else None
        sr = resolve_sample_rate(in_id, False, SR)
        block = int(int(p.get("chunk_ms", 250)) * sr / 1000)
        cb = AudioCallbacks(
            pass_through=False, block_frame=block, cross_fade_overlap_size=pr["cross_fade_overlap_size"],
            extra_convert_size=pr["extra_convert_size"], model_path=pr["model_path"], index_path=pr["index_path"],
            f0_method=pr["f0_method"], embedder_model=pr["embedder_model"], embedder_model_custom=pr["embedder_model_custom"],
            silent_threshold=pr["silent_threshold"], f0_up_key=pr["f0_up_key"], index_rate=pr["index_rate"],
            protect=pr["protect"], volume_envelope=pr["volume_envelope"], f0_autotune=pr["autotune"],
            f0_autotune_strength=pr["autotune_strength"], proposed_pitch=pr["proposed_pitch"],
            proposed_pitch_threshold=pr["proposed_pitch_threshold"],
            input_audio_gain=pr["input_audio_gain"] / 100, output_audio_gain=pr["output_audio_gain"] / 100,
            monitor_audio_gain=float(p.get("monitor_audio_gain", 100)) / 100, monitor=mon_id is not None,
            vad_enabled=pr["vad_enabled"], vad_sensitivity=3, vad_frame_ms=30, sid=pr["sid"],
            formant_shifting=pr["formant_shifting"], formant_qfrency=pr["formant_qfrency"],
            formant_timbre=pr["formant_timbre"], audio_sample_rate=sr,
        )
        _dev["cb"], _dev["params"] = cb, pr
        cb.audio.start(input_device_id=in_id, output_device_id=out_id, output_monitor_id=mon_id,
                       exclusive_mode=bool(p.get("exclusive")), asio_input_channel=-1, asio_output_channel=-1,
                       asio_output_monitor_channel=-1, block_frame=block, audio_sample_rate=sr)
        _set(model=model["name"])

        def wait_ready():
            t0 = time.time()
            while _dev["cb"] is cb and not cb.vc.ready:
                proc = getattr(cb.vc, "_process", None)
                if proc is not None and not proc.is_alive():
                    _set(error="Η φόρτωση της φωνής απέτυχε (δες το παράθυρο της εφαρμογής).", loading=False)
                    device_stop()
                    return
                if time.time() - t0 > 300:
                    _set(error="Η φόρτωση άργησε πολύ.")
                    device_stop()
                    return
                time.sleep(0.2)
            _set(loading=False)

        threading.Thread(target=wait_ready, daemon=True).start()
        return status()
    except Exception as e:
        device_stop()
        _set(error=str(e))
        raise


def _seed_device_start(p: dict) -> dict:
    """Seed-VC σε συσκευές: μία ροή εισόδου/εξόδου, κάθε μπλοκ περνά από τον worker."""
    import queue

    import sounddevice as sd

    in_id, out_id = int(p["input_device"]), int(p["output_device"])
    mon = p.get("monitor_device")
    mon_id = int(mon) if mon not in (None, "", "none") else None
    sr = SR
    try:
        sd.check_input_settings(device=in_id, samplerate=SR, channels=1)
        sd.check_output_settings(device=out_id, samplerate=SR, channels=1)
    except Exception:  # noqa: BLE001
        sr = int(sd.query_devices(in_id)["default_samplerate"])
    _set(engine=p["engine"])
    sl = SeedLive(p["reference"], p, samplerate=sr, eid=p["engine"])
    st = {"sl": sl, "ms": sl.warmup_ms, "vol": 0.0, "streams": [], "monq": None,
          "mon_gain": float(p.get("monitor_audio_gain", 100)) / 100}
    _dev["seed"] = st
    _set(model=f"{sl.ref_name} ({sl.ename})", latency=sl.warmup_ms)
    bf = sl.block_frame
    out_ch = max(1, min(2, int(sd.query_devices(out_id)["max_output_channels"])))

    def cb(indata, outdata, frames, t, status):  # noqa: ARG001
        try:
            x = indata[:, 0].copy() if indata.ndim > 1 else indata.copy()
            y, vol, ms = sl.process(x)
            st["ms"], st["vol"] = ms, vol
            y = y[:frames] if y.size >= frames else np.pad(y, (0, frames - y.size))
            outdata[:] = np.repeat(y[:, None], outdata.shape[1], axis=1)
            q = st["monq"]
            if q is not None:
                try:
                    q.put_nowait(y * st["mon_gain"])
                except queue.Full:
                    pass
        except Exception as e:  # noqa: BLE001
            outdata[:] = 0
            _set(error=str(e))

    stream = sd.Stream(device=(in_id, out_id), samplerate=sr, blocksize=bf, channels=(1, out_ch),
                       dtype="float32", callback=cb, latency="low")
    st["streams"].append(stream)
    if mon_id is not None:
        st["monq"] = queue.Queue(maxsize=4)
        mon_ch = max(1, min(2, int(sd.query_devices(mon_id)["max_output_channels"])))

        def mcb(outdata, frames, t, status):  # noqa: ARG001
            try:
                y = st["monq"].get_nowait()
                y = y[:frames] if y.size >= frames else np.pad(y, (0, frames - y.size))
                outdata[:] = np.repeat(y[:, None], outdata.shape[1], axis=1)
            except queue.Empty:
                outdata[:] = 0

        ms_ = sd.OutputStream(device=mon_id, samplerate=sr, blocksize=bf, channels=mon_ch, dtype="float32",
                              callback=mcb, latency="low")
        st["streams"].append(ms_)
    for s_ in st["streams"]:
        s_.start()
    _set(loading=False)
    return status()


def device_config(changes: dict) -> dict:
    if _dev.get("seed") is not None:
        st = _dev["seed"]
        st["sl"].config(changes)
        if "monitor_audio_gain" in changes:
            st["mon_gain"] = float(changes["monitor_audio_gain"]) / 100
        return status()
    cb = _dev["cb"]
    if cb is None:
        raise RuntimeError("Δεν τρέχει live σε συσκευές.")
    a = cb.audio
    m = {"f0_up_key": "f0_up_key", "index_rate": "index_rate", "protect": "protect",
         "volume_envelope": "volume_envelope", "autotune": "f0_autotune", "autotune_strength": "f0_autotune_strength",
         "proposed_pitch": "proposed_pitch", "proposed_pitch_threshold": "proposed_pitch_threshold"}
    for k, v in changes.items():
        if k in m:
            setattr(a, m[k], v)
        elif k == "input_audio_gain":
            a.input_audio_gain = float(v) / 100
        elif k == "output_audio_gain":
            a.output_audio_gain = float(v) / 100
        elif k in ("silent_threshold", "vad_enabled", "formant_shifting"):
            cb.vc.send_config({k: v})
    return status()


def device_record(on: bool) -> dict:
    if _dev.get("seed") is not None:
        _set(recording=_dev["seed"]["sl"].record(on))
        return status()
    cb = _dev["cb"]
    if cb is None:
        raise RuntimeError("Δεν τρέχει live.")
    if on:
        path = RECORDINGS / f"live_{time.strftime('%Y%m%d_%H%M%S')}.wav"
        cb.vc.send_config({"record_start": True, "record_audio_path": str(path), "export_format": "WAV"})
        _set(recording=path.name)
    else:
        cb.vc.send_config({"record_stop": True})
        _set(recording=None)
    return status()


def device_stop() -> dict:
    st = _dev.get("seed")
    _dev["seed"] = None
    if st is not None:
        for s_ in st["streams"]:
            try:
                s_.stop()
                s_.close()
            except Exception:  # noqa: BLE001
                pass
        st["sl"].close()
    cb = _dev["cb"]
    _dev["cb"] = None
    if cb is not None:
        try:
            cb.audio.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            cb.vc.stop()
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        if _state["mode"] == "devices":
            _state.update(mode=None, loading=False, model=None, recording=None, engine=None)
    return status()
