"""Worker για το Seed-VC (zero-shot φωνή & τραγούδι). Τρέχει μέσα στον φάκελο του Seed-VC."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())

import soundfile as sf  # noqa: E402
from worker_base import serve  # noqa: E402

_w = None


def wrapper():
    global _w
    if _w is None:
        from seed_vc_wrapper import SeedVCWrapper

        print("Φόρτωση Seed-VC…", flush=True)
        _w = SeedVCWrapper()
    return _w


def prepare(req, progress):
    progress(stage="Κατέβασμα μοντέλων Seed-VC (~1.5 GB)…")
    wrapper()
    return {"ok": True}


def convert(req, progress):
    w = wrapper()
    singing = bool(req.get("singing"))
    progress(stage="Seed-VC: μετατροπή…")
    gen = w.convert_voice(
        source=req["source"], target=req["reference"],
        diffusion_steps=int(req.get("steps", 30 if singing else 25)),
        length_adjust=float(req.get("length_adjust", 1.0)),
        inference_cfg_rate=float(req.get("cfg", 0.7)),
        f0_condition=singing,
        auto_f0_adjust=bool(req.get("auto_pitch", not singing)),
        pitch_shift=int(req.get("pitch", 0)),
        stream_output=False,
    )
    # η convert_voice είναι generator: με stream_output=False το αποτέλεσμα έρχεται στο StopIteration
    audio = None
    if hasattr(gen, "__next__"):
        try:
            while True:
                next(gen)
        except StopIteration as e:
            audio = e.value
    else:
        audio = gen
    if audio is None:
        raise RuntimeError("Το Seed-VC δεν έβγαλε ήχο.")
    sr = 44100 if singing else 22050
    sf.write(req["output"], audio, sr)
    return {"sr": sr}


if __name__ == "__main__":
    serve({"prepare": prepare, "convert": convert, "ping": lambda r, p: {"pong": True}})
