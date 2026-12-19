#!/bin/bash
# Installiert/aktiviert den gnos-ng-Dienst (Start beim Booten). Startet ihn NICHT.
set -e
cd "$(dirname "$0")/.."
chmod +x tools/gnos-service-run.sh
sudo install -m 644 etc/systemd/gnos-ng.service /etc/systemd/system/gnos-ng.service
sudo systemctl daemon-reload
sudo systemctl enable gnos-ng.service
echo "Installiert. Starten: sudo systemctl start gnos-ng   Oberflaeche: tmux attach -t gnos"
