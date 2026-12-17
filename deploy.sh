#!/bin/sh
set -eu

if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != '--git' ]; }; then
    printf '%s\n' 'Usage: deploy.sh [--git]' >&2
    exit 2
fi

repo_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)

use_color=0
if [ -t 1 ]; then
    use_color=1
fi
server_setup="use_color=$use_color
set -e
cd dev/norcalisthenics"
server_messages='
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

listWorkingFiles()
{
    # Filter the list before rsync can interpret a missing path as a deletion.
    set -- . ':(exclude).aws' ':(exclude).env*' ':(exclude).agents' \
        ':(exclude).claude' ':(exclude).codex' ':(exclude)data/backups' \
        ':(exclude)shared-storage.json*' ':(exclude)data/shared-storage.json*' \
        ':(exclude)data/restored-scale' ':(exclude)data/workout-data.tsv*' \
        ':(exclude)data/workout-library.tsv*' ':(exclude)data/wii/wiiboard_weights.csv*'
    git -C "$repo_dir" diff --name-only --diff-filter=ACDMT --no-renames -z HEAD -- "$@"
}

if [ "$#" -eq 0 ]; then
    ssh_command='ssh -o BatchMode=yes -o ConnectTimeout=5 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=2'
    temp_dir=$(mktemp -d)
    trap 'rm -f "$temp_dir/files" "$temp_dir/status"; rmdir "$temp_dir"' EXIT
    file_list=$temp_dir/files
    listWorkingFiles > "$file_list"
    if [ ! -s "$file_list" ]; then
        printf '%s\n' 'No working-tree files to upload.'
        exit 0
    fi

    printf '%s\n' 'Connecting to rpi to back up live data...'
    backup_dir=$($ssh_command rpi '
set -eu
umask 077
cd "$HOME"
site_data=dev/norcalisthenics/data
test -f "$site_data/shared-storage.json"
mkdir -p "$HOME/protein-deploy-backups"
backup=$(mktemp -d "$HOME/protein-deploy-backups/$(date +%Y%m%d-%H%M%S)-XXXXXX")
printf "%s\n" "Creating archive on the Pi: $backup" >&2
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
tar --checkpoint=1000 --checkpoint-action=echo -czf "$backup/site-data.tar.gz.partial" "$@"
printf "%s\n" "Verifying the archive..." >&2
tar -tzf "$backup/site-data.tar.gz.partial" >/dev/null
mv "$backup/site-data.tar.gz.partial" "$backup/site-data.tar.gz"
printf "%s\n" "$backup"
')
    printf 'Pi data backup: %s\n' "$backup_dir/site-data.tar.gz"

    printf '%s\n' 'Uploading working files to rpi...'
    (
        rsync_status=0
        rsync -aii --no-times --checksum -e "$ssh_command" --timeout=60 --info=del1,progress2,stats1 \
            --out-format='file %i %b %n' \
            --from0 --files-from="$file_list" --delete-missing-args --delay-updates \
            --backup --backup-dir="$backup_dir/replaced-files" \
            "$repo_dir/" rpi:dev/norcalisthenics/ || rsync_status=$?
        printf '%s\n' "$rsync_status" > "$temp_dir/status"
    ) | awk -v use_color="$use_color" '
    {
        # Progress updates can precede a file record on the same line.
        if (match($0, /^.*\r/)) {
            printf "%s", substr($0, 1, RLENGTH)
            $0 = substr($0, RLENGTH + 1)
        }
        if ($0 !~ /^file /) {
            print
            fflush()
            next
        }
        item = substr($0, 6, 11)
        if (item !~ /^([<>ch.][fL]|\*deleting)/) next
        name = substr($0, 18)
        sub(/^[^ ]+ /, "", name)
        status = " M"
        color = 31
        matched = item ~ /^\.[fL] +$/
        if (matched) color = 32
        if (substr(item, 3) == "+++++++++") {
            status = "A "
            color = 32
        }
        if (item ~ /^\*deleting/) status = " D"
        if (use_color) printf "\033[%dm%s\033[0m %s\n", color, status, name
        else printf "%s %s%s\n", status, name, matched ? " (already matches)" : ""
        fflush()
    }'
    read -r rsync_status < "$temp_dir/status"
    if [ "$rsync_status" -ne 0 ]; then
        exit "$rsync_status"
    fi
    $ssh_command rpi "$server_setup
$server_messages"
    exit 0
fi

# git pushall also gets its push list from git remote.
remotes=$(git -C "$repo_dir" remote)
export GIT_SSH_COMMAND='ssh -o ConnectTimeout=5 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 -o TCPKeepAlive=yes'

git -C "$repo_dir" push forgejo

ssh -t rpi "$server_setup
git pull --ff-only
$server_messages"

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
