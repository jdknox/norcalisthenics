#!/bin/sh
set -eu

# Pulls the phone's Bluetooth HCI snoop log over adb (no root) and prints the scale's ATT traffic.
# Once: Developer options > Enable Bluetooth HCI snoop log > Enabled filtered, then turn Bluetooth off and on.
# Each run: use the app, note the clock time of what you did, then run this and look near that time.
# Usage: pull_snoop.sh [ADDRESS]  (no address dumps every LE connection, each tagged with its peer)
address=${1-}
source_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
data_dir=$source_dir/../../data/arboleaf
stamp=$(date +%Y-%m-%d-%H%M%S)
log_path=$data_dir/btsnoop-$stamp.log
dump_path=$data_dir/btsnoop-$stamp.att.txt
app_log_path=$data_dir/app-$stamp.log

# The full bug report is about 30 MB of mostly unrelated phone state; keep only the snoop log.
report_dir=$(mktemp -d "${TMPDIR:-/tmp}/arboleaf-bugreport.XXXXXX")
trap 'rm -rf "$report_dir"' 0
adb bugreport "$report_dir/bugreport.zip"
unzip -p "$report_dir/bugreport.zip" FS/data/misc/bluetooth/logs/btsnoop_hci.log.filtered > "$log_path"

# The app never logs its writes, but its page changes and GATT connects/disconnects give the timeline.
app_uid=$(adb shell pm list packages -U com.qingniu.arboleaf | sed 's/.*uid://')
adb logcat -d --uid="$app_uid" > "$app_log_path"

python3 -I "$source_dir/att_dump.py" "$log_path" $address > "$dump_path"
# The full log is git-ignored; the trimmed one keeps only this device's connections for the repo.
if [ -n "$address" ]; then
    python3 -I "$source_dir/trim_snoop.py" "$log_path" "$data_dir/btsnoop-$stamp-$(printf '%s' "$address" | tr -d :).log" "$address"
fi
grep -v ' rx ATT 1b 12 00 20 04 01 25' "$dump_path" | grep -E ' (tx ATT (12|52|d2)|LE connect|disconnect)'
grep -E 'BluetoothGatt: (onConnectionState|disconnect)|onPageFinished url => [^#]*#/$' "$app_log_path" | cut -c1-160
printf '%s\n' "Snoop log: $log_path" "Full ATT dump: $dump_path" "App log: $app_log_path"
