#!/bin/sh
set -eu

source_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
remote=rpi
runtime_dir=/home/knox/.local/share/norcalisthenics/renpho
service=pi_renpho_tape.service

ssh "$remote" mkdir -p "$runtime_dir"
rsync -a --checksum "$source_dir/tapereader.py" "$source_dir/$service" "$remote:$runtime_dir/"
ssh "$remote" "sudo install -m 644 $runtime_dir/$service /etc/systemd/system/"
ssh "$remote" sudo systemctl daemon-reload
ssh "$remote" sudo systemctl enable $service
ssh "$remote" sudo systemctl restart $service
ssh "$remote" systemctl is-active $service
printf '%s\n' "Check-mark saves: $remote:$runtime_dir/tape-saves.csv; live log: ssh $remote journalctl -fu $service"
