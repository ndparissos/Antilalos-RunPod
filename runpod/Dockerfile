# Antilalos για RunPod (Linux + NVIDIA). Το φτιάχνει μόνο του το GitHub Action (.github/workflows/docker.yml)
# και το ανεβάζει στο ghcr.io/ndparissos/antilalos-runpod. Μοντέλα, φωνές και αποτελέσματα μένουν στο /workspace.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UV_LINK_MODE=copy \
    ANTILALOS_HOST=0.0.0.0 \
    ANTILALOS_PORT=7870 \
    ANTILALOS_DATA=/workspace/antilalos

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv ca-certificates curl ffmpeg libsndfile1 libportaudio2 libgomp1 openssh-server tini \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /opt/antilalos

COPY requirements.txt ./
# compiler: το diffq (audio-separator) και το pyworld (Vevo2/SoulX) δεν έχουν έτοιμα wheels για Linux.
# Μένει στο image, γιατί οι μηχανές zero-shot εγκαθίστανται μέσα από την εφαρμογή.
RUN apt-get update && apt-get install -y --no-install-recommends build-essential python3-dev \
    && uv venv /opt/venv --python /usr/bin/python3 \
    && uv pip install --python /opt/venv/bin/python -r requirements.txt \
         torch==2.11.0 torchvision==0.26.0 torchaudio==2.11.0 \
         --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match \
    && rm -rf /var/lib/apt/lists/* /root/.cache

COPY engine ./engine
COPY app ./app
COPY static ./static
COPY run.py ./
COPY runpod/start.sh /start.sh
RUN chmod +x /start.sh && /opt/venv/bin/python -m compileall -q app engine/rvc >/dev/null || true

EXPOSE 7870
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/start.sh"]
