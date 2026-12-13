"""Ρυθμίσεις της εφαρμογής (data/settings.json)."""

import json
import threading

from .paths import DATA

_FILE = DATA / "settings.json"
_lock = threading.Lock()

DEFAULTS = {
    "f0_method": "rmvpe",
    "embedder_model": "contentvec",
    "export_format": "WAV",
    "index_rate": 0.5,
    "protect": 0.33,
    "volume_envelope": 1.0,
    "separator_model": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
    "karaoke_model": "mel_band_roformer_karaoke_becruily.ckpt",
    "dereverb_model": "dereverb_mel_band_roformer_anvuew_sdr_19.1729.ckpt",
    "denoise_model": "denoise_mel_band_roformer_aufr33_sdr_27.9959.ckpt",
    "tts_voice": "el-GR-AthinaNeural",
    "live": {},
    "open_browser": True,
}


def load() -> dict:
    with _lock:
        try:
            data = json.loads(_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in data.items() if k in DEFAULTS})
    return out


def save(changes: dict) -> dict:
    cur = load()
    for k, v in changes.items():
        if k in DEFAULTS and v is not None:
            cur[k] = v
    with _lock:
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(_FILE)
    return cur
