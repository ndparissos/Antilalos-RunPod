"""Live μετατροπή φωνής.

1) Browser: το μικρόφωνο του browser στέλνει μπλοκ 48 kHz float32 μέσω WebSocket, ο server τα
   μετατρέπει και τα στέλνει πίσω. Δουλεύει τοπικά ΚΑΙ στο RunPod.
2) Συσκευές (μόνο τοπικά): ο server ανοίγει απευθείας είσοδο/έξοδο ήχου των Windows
   (π.χ. μικρόφωνο -> VB-Cable για Discord/OBS), όπως το realtime GUI του RVC.
"""

import asyncio
import json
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
          "error": None, "loading": False}
_lock = threading.Lock()

# ρυθμίσεις που αλλάζουν ανά μπλοκ, χωρίς επαναφόρτωση
FAST = ("f0_up_key", "index_rate", "protect", "volume_envelope", "autotune", "autotune_strength",
        "proposed_pitch", "proposed_pitch_threshold", "input_audio_gain", "output_audio_gain")


def status() -> dict:
    with _lock:
        s = dict(_state)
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


def _req_kwargs(pr: dict) -> dict:
    return dict(f0_up_key=pr["f0_up_key"], index_rate=pr["index_rate"], protect=pr["protect"],
                volume_envelope=pr["volume_envelope"], f0_autotune=pr["autotune"],
                f0_autotune_strength=pr["autotune_strength"], proposed_pitch=pr["proposed_pitch"],
                proposed_pitch_threshold=pr["proposed_pitch_threshold"])


def _set(**kw):
    with _lock:
        _state.update(kw)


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
        model = library.get(init["model"])
        params = _params(model, init)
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
                             embedder_model=params["embedder_model"], embedder_model_custom=None,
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
        _set(mode=None, loading=False, model=None, recording=None)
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
_dev = {"cb": None, "params": None}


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
    try:
        from rvc.realtime.audio import resolve_sample_rate
        from rvc.realtime.callbacks import AudioCallbacks

        model = library.get(p["model"])
        pr = _params(model, p)
        in_id, out_id = int(p["input_device"]), int(p["output_device"])
        mon = p.get("monitor_device")
        mon_id = int(mon) if mon not in (None, "", "none") else None
        sr = resolve_sample_rate(in_id, False, SR)
        block = int(int(p.get("chunk_ms", 250)) * sr / 1000)
        cb = AudioCallbacks(
            pass_through=False, block_frame=block, cross_fade_overlap_size=pr["cross_fade_overlap_size"],
            extra_convert_size=pr["extra_convert_size"], model_path=pr["model_path"], index_path=pr["index_path"],
            f0_method=pr["f0_method"], embedder_model=pr["embedder_model"], embedder_model_custom=None,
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


def device_config(changes: dict) -> dict:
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
            _state.update(mode=None, loading=False, model=None, recording=None)
    return status()
