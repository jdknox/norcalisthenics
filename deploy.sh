#!/bin/sh
set -eu

case "$#:$*" in
    0:|1:--git|'2:--git -f'|'2:-f --git') ;;
    *) printf '%s\n' 'Usage: deploy.sh [--git [-f]]' >&2; exit 2 ;;
esac

repo_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)

ssh_options='-o ConnectTimeout=5 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=2'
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
    ssh_command="ssh -o BatchMode=yes $ssh_options"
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

runGitDeployCommand()
(
    if [ "$use_color" -eq 0 ]; then
        exec "$@"
    fi

    status_file=$(mktemp) || exit 1
    trap 'rm -f "$status_file"' EXIT
    (
        command_status=0
        "$@" || command_status=$?
        printf '%s\n' "$command_status" > "$status_file"
    ) 2>&1 | awk '
    {
        line_end = sub(/\r$/, "") ? "\r\n" : "\n"
        if ($0 ~ /^Deploy refused:/) color = "31"
        else if ($0 ~ /^Moved matching untracked file:/) color = "33"
        else if ($0 ~ /^(remote: )?(error:|fatal:|Aborting)/) color = "38;5;208"
        else if ($0 ~ /^(remote: )?(hint:|advice:|Please )/) color = 36
        else color = 0
        if (color) printf "\033[%sm%s\033[0m%s", color, $0, line_end
        else printf "%s%s", $0, line_end
        fflush()
    }' || exit "$?"
    read -r command_status < "$status_file" || exit 1
    exit "$command_status"
)

sendDeployHelper()
{
    helper=$repo_dir/deploy-preflight.py
    wc -c < "$helper"
    cat "$helper" "$@"
}

if [ "$#" -eq 2 ]; then
    deploy_temp=$(mktemp -d "${TMPDIR:-/tmp}/protein-git-deploy.XXXXXXXX")
    trap 'rm -f "$deploy_temp/manifest"; rmdir "$deploy_temp"' EXIT
    backup_id=${deploy_temp##*/}
    git -C "$repo_dir" ls-tree -r -z HEAD > "$deploy_temp/manifest"
    helper_command="python3 -c 'import sys; exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))'"
    printf '%s\n' 'Checking Pi changes against the local commit...'
    sendDeployHelper "$deploy_temp/manifest" | runGitDeployCommand ssh $ssh_options -o BatchMode=yes -T rpi "$server_setup
$helper_command prepare $backup_id"
fi

# git pushall also gets its push list from git remote.
remotes=$(git -C "$repo_dir" remote)
export GIT_SSH_COMMAND='ssh -o ConnectTimeout=5 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 -o TCPKeepAlive=yes'

printf '%s\n' 'Pushing to Forgejo...'
runGitDeployCommand git -C "$repo_dir" -c color.ui=always push forgejo

printf '%s\n' 'Pulling on rpi...'
server_pull="
export GIT_SSH_COMMAND='ssh $ssh_options'
git -c color.ui=always -c color.diff=always pull --ff-only"
if [ "$#" -eq 2 ]; then
    sendDeployHelper | runGitDeployCommand ssh $ssh_options -o BatchMode=yes -T rpi "$server_setup
$server_pull </dev/null
$helper_command verify $backup_id
$server_messages"
else
    runGitDeployCommand ssh $ssh_options -t rpi "$server_setup
$server_pull
$server_messages"
fi

push_status=0
for remote in $remotes; do
    if [ "$remote" = forgejo ]; then
        continue
    fi
    printf 'Pushing %s\n' "$remote"
    if runGitDeployCommand git -C "$repo_dir" -c color.ui=always push "$remote"; then
        :
    else
        printf 'Push failed: %s\n' "$remote" >&2
        push_status=1
    fi
done
exit "$push_status"
