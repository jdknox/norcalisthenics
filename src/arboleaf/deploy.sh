#!/bin/sh
set -eu

source_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
remote=rpi
runtime_dir=/home/knox/.local/share/norcalisthenics/arboleaf

ssh "$remote" mkdir -p "$runtime_dir"
rsync -a --checksum --exclude=__pycache__ "$source_dir/" "$remote:$runtime_dir/"
ssh "$remote" sudo install -m 644 "$runtime_dir/pi_arboleaf_logger.service" "$runtime_dir/pi_arboleaf_dashboard.service" /etc/systemd/system/
ssh "$remote" sudo systemctl daemon-reload
ssh "$remote" sudo systemctl enable pi_arboleaf_logger.service pi_arboleaf_dashboard.service
ssh "$remote" sudo systemctl restart pi_arboleaf_logger.service pi_arboleaf_dashboard.service
ssh "$remote" systemctl is-active pi_arboleaf_logger.service pi_arboleaf_dashboard.service
printf '%s\n' 'Kitchen scale: http://rpi:8012 (or use the Pi IP address).'
