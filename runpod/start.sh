#!/usr/bin/env bash
# Εκκίνηση στο RunPod. Ό,τι πρέπει να μείνει (φωνές, μοντέλα μηχανής, αποτελέσματα) πάει στο /workspace,
# που είναι ο μόνιμος δίσκος του pod (Volume Disk ή Network Volume).
set -euo pipefail
cd /opt/antilalos
WS="${ANTILALOS_DATA:-/workspace/antilalos}"
mkdir -p "$WS/engine-models"

# τα μεγάλα αρχεία της μηχανής (rmvpe, contentvec, pretrained) -> μόνιμος δίσκος, για να μην ξανακατεβαίνουν
for d in predictors embedders pretraineds formant; do
  src="engine/rvc/models/$d"
  dst="$WS/engine-models/$d"
  if [ ! -L "$src" ]; then
    mkdir -p "$dst"
    cp -rn "$src/." "$dst/" 2>/dev/null || true
    rm -rf "$src"
    ln -s "$dst" "$src"
  fi
done

if [ -z "${ANTILALOS_PASSWORD:-}" ]; then
  echo
  echo "  ✖ Λείπει ο κωδικός. Βάλε ANTILALOS_PASSWORD στα Environment Variables του template (το link του RunPod είναι δημόσιο)."
  echo
  sleep 30
  exit 1
fi

# SSH (προαιρετικό): το RunPod δίνει το δημόσιο κλειδί σου στο PUBLIC_KEY
if [ -n "${PUBLIC_KEY:-}" ]; then
  mkdir -p /root/.ssh && chmod 700 /root/.ssh
  echo "$PUBLIC_KEY" >> /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys
  ssh-keygen -A >/dev/null 2>&1 || true
  mkdir -p /run/sshd && /usr/sbin/sshd || true
fi

echo
echo "  Antilalos (RunPod) · έκδοση $(grep -oP 'VERSION = "\K[^"]+' app/version.py)"
echo "  Άνοιξέ το από το RunPod: Connect → HTTP Service [Port 7870]"
echo "  Μόνιμα αρχεία: $WS"
echo
exec /opt/venv/bin/python run.py
