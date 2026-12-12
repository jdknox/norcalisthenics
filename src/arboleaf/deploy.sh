#!/bin/sh
set -eu

source_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
remote=rpi
runtime_dir=/home/knox/.local/share/norcalisthenics/arboleaf

ssh "$remote" mkdir -p "$runtime_dir"
rsync -a --checksum --exclude=__pycache__ "$source_dir/" "$remote:$runtime_dir/"
services='pi_arboleaf_logger.service pi_arboleaf_dashboard.service pi_cs10e_logger.service'
ssh "$remote" "cd $runtime_dir && sudo install -m 644 $services /etc/systemd/system/"
ssh "$remote" sudo systemctl daemon-reload
ssh "$remote" sudo systemctl enable $services
ssh "$remote" sudo systemctl restart $services
ssh "$remote" systemctl is-active $services
printf '%s\n' 'Kitchen scale: http://rpi:8012 (or use the Pi IP address).'
