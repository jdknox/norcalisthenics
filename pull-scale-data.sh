#!/bin/sh
set -eu

# Copies the Pi's scale logs to the same paths here, so a local shared-server.py
# (http://localhost:8010/protein-loadout.html) sees the same weigh-ins and CS10E impedances.
# The Pi's files only ever grow, so they replace the local copies.
# Usage: pull-scale-data.sh [HOST]   (default rpi)
host=${1-rpi}
data_dir=.local/share/norcalisthenics
mkdir -p "$HOME/$data_dir/bia"
# The CS10E's step-ons, with their segment impedances, are in bia/cs10e_step_ons.csv too.
rsync -a "$host:$data_dir/bia/*.csv" "$HOME/$data_dir/bia/"
ls -l "$HOME/$data_dir/bia"
