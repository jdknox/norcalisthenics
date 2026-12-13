#!/bin/sh
set -eu

since=${SSH_ORIGINAL_COMMAND:-}
case "$since" in
    ''|*[!0-9]*) exit 2 ;;
esac

exec /usr/bin/journalctl --user -u pi-wifi-band.service --no-pager --output=json \
    --follow --lines=all --since "@$since" --grep ' Pi Wi-Fi (fell back|recovered) to '
