"""Διαδρομές και ρύθμιση περιβάλλοντος για τη μηχανή (Applio).

Πρέπει να γίνει import ΠΡΙΝ από οτιδήποτε της μηχανής: η μηχανή διαβάζει τα
os.getcwd() και APPLIO_* τη στιγμή που φορτώνεται.
"""

import os
import sys
from pathlib import Path

from .edition import EDITION

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
DATA = Path(os.environ.get("ANTILALOS_DATA") or (ROOT / "data")).resolve()

MODELS = DATA / "models"          # η βιβλιοθήκη φωνών: models/<όνομα>/<όνομα>.pth (+ .index)
UPLOADS = DATA / "uploads"        # ό,τι ανεβάζει ο χρήστης
OUTPUTS = DATA / "outputs"        # αποτελέσματα
TRAINING = DATA / "training"      # φάκελοι εκπαίδευσης (τα «logs» του RVC)
DATASETS = DATA / "datasets"      # datasets για εκπαίδευση
SEPARATOR_MODELS = DATA / "separator-models"
RECORDINGS = DATA / "recordings"
PRETRAINED = DATA / "pretrained"  # δικά σου pretrained G/D για εκπαίδευση
EMBEDDERS = DATA / "embedders"    # δικοί σου embedders (φάκελος με pytorch_model.bin + config.json)

for p in (MODELS, UPLOADS, OUTPUTS, TRAINING, DATASETS, SEPARATOR_MODELS, RECORDINGS, PRETRAINED, EMBEDDERS):
    p.mkdir(parents=True, exist_ok=True)

os.environ.setdefault("APPLIO_ROOT", str(ENGINE))
os.environ["APPLIO_LOGS_DIR"] = str(TRAINING)
os.environ.setdefault("APPLIO_CONFIG_DIR", str(DATA / "engine-config"))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
# ffmpeg.exe/ffprobe.exe κατεβαίνουν στον φάκελο της μηχανής στα Windows
os.environ["PATH"] = str(ENGINE) + os.pathsep + os.environ.get("PATH", "")

os.chdir(ENGINE)
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

IS_LOCAL = EDITION == "local"
