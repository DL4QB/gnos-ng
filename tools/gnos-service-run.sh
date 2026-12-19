#!/bin/bash
# Startet gnos in der tmux-Sitzung "gnos" und bleibt, bis gnos endet.
# Endet gnos (Absturz oder Beenden), endet dieses Skript; systemd startet neu.
# Oberflaeche: tmux attach -t gnos   (Abkoppeln: Strg+b, d)
cd "$(dirname "$0")/.." || exit 1
S=gnos
tmux kill-session -t "$S" 2>/dev/null
tmux new-session -d -s "$S" -x 120 -y 40 \
  "python3 -m gnos_ng ${GNOS_ARGS:---config instances/dl4qb-2/gnos.ini --no-mercury}" || exit 1
trap 'tmux kill-session -t "$S" 2>/dev/null; exit 0' TERM INT
while tmux has-session -t "$S" 2>/dev/null; do sleep 3; done
exit 1
