#!/bin/sh
set -eu

if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != '--working-tree' ]; }; then
    printf '%s\n' 'Usage: deploy.sh [--working-tree]' >&2
    exit 2
fi

repo_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)

if [ "$#" -eq 1 ]; then
    file_list=$(mktemp)
    trap 'rm -f "$file_list"' EXIT
    git -C "$repo_dir" ls-files -z --cached --others --exclude-standard > "$file_list"

    backup_dir=$(ssh rpi '
set -eu
umask 077
cd "$HOME"
site_data=dev/norcalisthenics/data
test -f "$site_data/shared-storage.json"
mkdir -p "$HOME/protein-deploy-backups"
backup=$(mktemp -d "$HOME/protein-deploy-backups/$(date +%Y%m%d-%H%M%S)-XXXXXX")
set --
for path in "$site_data"/shared-storage.json* "$site_data"/restored-scale \
    "$site_data"/workout-data.tsv* "$site_data"/workout-library.tsv* \
    "$site_data"/wii/wiiboard_weights.csv* \
    .local/share/norcalisthenics/bia/*.csv* \
    .local/share/norcalisthenics/arboleaf/*.csv* \
    .local/share/norcalisthenics/arboleaf/cs10e-context.txt \
    .local/share/norcalisthenics/kitchen-scale \
    .local/state/norcalisthenics-arboleaf
do
    if [ -e "$path" ]; then
        set -- "$@" "$path"
    fi
done
tar -czf "$backup/site-data.tar.gz" "$@"
tar -tzf "$backup/site-data.tar.gz" >/dev/null
printf "%s\n" "$backup"
')
    printf 'Pi data backup: %s\n' "$backup_dir/site-data.tar.gz"

    rsync -a --from0 --files-from="$file_list" --ignore-missing-args --delay-updates \
        --backup --backup-dir="$backup_dir/replaced-files" \
        --exclude='/.git/***' --exclude='/.aws/***' --exclude='/.env*' \
        --exclude='/.agents/***' --exclude='/.claude/***' --exclude='/.codex/***' \
        --exclude='/data/backups/***' --exclude='/shared-storage.json*' \
        --exclude='/data/shared-storage.json*' --exclude='/data/restored-scale/***' \
        --exclude='/data/workout-data.tsv*' --exclude='/data/workout-library.tsv*' \
        --exclude='/data/wii/wiiboard_weights.csv*' \
        "$repo_dir/" rpi:dev/norcalisthenics/
    printf '%s\n' 'Working files are live. Reload the site.' \
        'If shared-server.py changed, restart protein.service on the Pi.'
    exit 0
fi

# git pushall also gets its push list from git remote.
remotes=$(git -C "$repo_dir" remote)
export GIT_SSH_COMMAND='ssh -o ConnectTimeout=5 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 -o TCPKeepAlive=yes'

git -C "$repo_dir" push forgejo

use_color=0
if [ -t 1 ]; then
    use_color=1
fi
ssh -t rpi "use_color=$use_color"'
set -e
cd dev/norcalisthenics
git pull --ff-only
reload_message="Server repo updated. Reload the site."
if [ "$use_color" -eq 1 ]; then
    printf "\033[0;34m%s\033[0m\n" "$reload_message"
else
    printf "%s\n" "$reload_message"
fi
checkout_dir=$(pwd -P)
server_mtime=$(stat -c %Y shared-server.py)
now=$(date +%s)
processes=$(ps -eo pid=,etimes=,comm=,args=)
while read -r pid age process_name command script_path rest; do
    case "$process_name:$script_path" in
        python3:shared-server.py|python3:./shared-server.py) ;;
        *) continue ;;
    esac
    if [ "$(readlink "/proc/$pid/cwd")" != "$checkout_dir" ] || [ "$((now - age))" -ge "$server_mtime" ]; then
        continue
    fi

    restart_message="Restart the Python server to apply changes to shared-server.py."
    if [ "$use_color" -eq 1 ]; then
        printf "\033[1;38;5;208m%s\033[0m\n" "$restart_message"
    else
        printf "%s\n" "$restart_message"
    fi
    break
done <<EOF
$processes
EOF
'

push_status=0
for remote in $remotes; do
    if [ "$remote" = forgejo ]; then
        continue
    fi
    printf 'Pushing %s\n' "$remote"
    if git -C "$repo_dir" push "$remote"; then
        :
    else
        printf 'Push failed: %s\n' "$remote" >&2
        push_status=1
    fi
done
exit "$push_status"
