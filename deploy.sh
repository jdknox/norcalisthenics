#!/bin/sh
set -eu

# Deploys the site to the Pi as a snapshot of HEAD, never a guess about the Pi's state.
#
#   deploy.sh [--full]                 the committed files (HEAD); uncommitted edits are ignored. Then
#                                      pushes HEAD to every remote and resets the Pi checkout's git to it
#   deploy.sh [--full] --wip PATH...   HEAD plus the working-tree versions of the named files
#   deploy.sh [--full] --wip           HEAD plus every uncommitted change, after confirmation
#
# deploy-version.json on the Pi records the commit and WIP files the last deploy installed, so a
# deploy sends only what differs from that: files changed between that commit and HEAD, plus the
# last deploy's WIP files and this one's. --full, or a Pi whose commit is unknown here, sends every
# file and lets rsync compare checksums, which also repairs edits made on the Pi itself.
#
# The Pi keeps a manifest of the files the snapshot holds. Files that drop out of it are moved into
# that deploy's backup; anything the Pi made itself (data, logs) is never touched.

usage()
{
    printf '%s\n' 'Usage: deploy.sh [--full] [--wip [PATH...]]' >&2
    exit 2
}

full=0
if [ "$#" -gt 0 ] && [ "$1" = --full ]; then
    full=1
    shift
fi
wip=0
if [ "$#" -gt 0 ]; then
    if [ "$1" != --wip ]; then
        usage
    fi
    wip=1
    shift
fi

repo_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)
site_dir=dev/norcalisthenics
ssh_options='-o ConnectTimeout=5 -o ConnectionAttempts=1 -o ServerAliveInterval=5 -o ServerAliveCountMax=2'
ssh_command="ssh -o BatchMode=yes $ssh_options"
use_color=0
if [ -t 1 ]; then
    use_color=1
fi

# Tracked paths that stay on this machine: secrets, agent notes, backups and the Pi's own data.
isExcluded()
{
    case "$1" in
        .aws|.aws/*|.env*|.agents|.agents/*|.claude|.claude/*|.codex|.codex/*) return 0 ;;
        data/backups|data/backups/*|data/restored-scale|data/restored-scale/*) return 0 ;;
        shared-storage.json*|data/shared-storage.json*|data/workout-data.tsv*|data/workout-library.tsv*) return 0 ;;
        data/wii/wiiboard_weights.csv*) return 0 ;;
    esac
    return 1
}

# grep exits 1 when nothing matches; only a real error should stop the deploy.
filterLines()
{
    grep "$@" || [ "$?" -eq 1 ]
}

snapshot_dir=$(mktemp -d "${TMPDIR:-/tmp}/protein-deploy.XXXXXXXX")
trap 'rm -rf "$snapshot_dir"' EXIT
site=$snapshot_dir/site
mkdir "$site"

wip_list=$snapshot_dir/wip
: > "$wip_list"
if [ "$wip" -eq 1 ]; then
    if [ "$#" -eq 0 ]; then
        # Every uncommitted change: edited, deleted and new files that git does not ignore.
        git -C "$repo_dir" -c core.quotePath=false diff --name-only HEAD > "$snapshot_dir/changed"
        git -C "$repo_dir" -c core.quotePath=false ls-files --others --exclude-standard >> "$snapshot_dir/changed"
        while IFS= read -r path; do
            if isExcluded "$path"; then
                continue
            fi
            printf '%s\n' "$path" >> "$wip_list"
        done < "$snapshot_dir/changed"
        if [ ! -s "$wip_list" ]; then
            printf '%s\n' 'No uncommitted changes to send.' >&2
            exit 1
        fi
        printf '%s\n' 'Uncommitted files to send:'
        sed 's/^/  /' "$wip_list"
        printf 'Send these %s files with HEAD? [y/N] ' "$(wc -l < "$wip_list" | tr -d ' ')"
        read -r answer < /dev/tty
        if [ "$answer" != y ] && [ "$answer" != Y ]; then
            printf '%s\n' 'Deploy cancelled.'
            exit 1
        fi
    else
        for path in "$@"; do
            printf '%s\n' "$path" >> "$wip_list"
        done
    fi
fi

# The files the snapshot holds: HEAD's tracked files minus the excluded ones, with the WIP files
# that exist added and the ones deleted from the working tree taken out.
: > "$snapshot_dir/wip-present"
: > "$snapshot_dir/wip-deleted"
while IFS= read -r path; do
    if isExcluded "$path"; then
        printf 'Refusing to deploy %s: it stays on this machine.\n' "$path" >&2
        exit 2
    fi
    if [ -d "$repo_dir/$path" ] && [ ! -L "$repo_dir/$path" ]; then
        printf 'Name files, not directories: %s\n' "$path" >&2
        exit 2
    fi
    if [ -e "$repo_dir/$path" ] || [ -L "$repo_dir/$path" ]; then
        printf '%s\n' "$path" >> "$snapshot_dir/wip-present"
    elif git -C "$repo_dir" cat-file -e "HEAD:$path" 2>/dev/null; then
        printf '%s\n' "$path" >> "$snapshot_dir/wip-deleted"
    else
        printf 'No such file in the working tree or HEAD: %s\n' "$path" >&2
        exit 2
    fi
done < "$wip_list"
git -C "$repo_dir" -c core.quotePath=false ls-tree -r --full-tree HEAD | sed -n 's/^[0-7]* blob [0-9a-f]*\t//p' > "$snapshot_dir/tree"
while IFS= read -r path; do
    if ! isExcluded "$path"; then
        printf '%s\n' "$path"
    fi
done < "$snapshot_dir/tree" > "$snapshot_dir/head-files"
{
    filterLines -vxF -f "$snapshot_dir/wip-deleted" "$snapshot_dir/head-files"
    cat "$snapshot_dir/wip-present"
    printf '%s\n' deploy-version.json
} | sort -u > "$snapshot_dir/files"

# The commit and WIP files the Pi runs now. A test passes them in a file instead of asking the Pi.
if [ -n "${DEPLOY_SNAPSHOT_ONLY-}" ]; then
    cp "${DEPLOY_BASE_VERSION:-/dev/null}" "$snapshot_dir/base.json"
else
    printf 'Deploying %s' "$(git -C "$repo_dir" log -1 --format='%h %s' HEAD)"
    if [ -s "$wip_list" ]; then
        printf ' plus %s uncommitted file(s)' "$(wc -l < "$wip_list" | tr -d ' ')"
    fi
    printf '\n%s\n' 'Connecting to rpi to back up live data...'
    pi_reply=$($ssh_command rpi '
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
    .local/share/norcalisthenics/renpho/*.csv* \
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
cat dev/norcalisthenics/deploy-version.json 2>/dev/null || true
')
    backup_dir=$(printf '%s\n' "$pi_reply" | sed -n 1p)
    printf '%s\n' "$pi_reply" | sed 1d > "$snapshot_dir/base.json"
    printf 'Pi data backup: %s\n' "$backup_dir/site-data.tar.gz"
fi
python3 - "$snapshot_dir/base.json" > "$snapshot_dir/base" <<'EOF'
import json
import sys

handle = open(sys.argv[1])
text = handle.read()
handle.close()
try:
    version = json.loads(text)
except ValueError:
    version = {}
print(version.get('commit', ''))
for path in version.get('wip', []):
    print(path)
EOF
base_commit=$(sed -n 1p "$snapshot_dir/base")
sed 1d "$snapshot_dir/base" > "$snapshot_dir/base-wip"
if [ "$full" -eq 0 ] && { [ -z "$base_commit" ] || ! git -C "$repo_dir" cat-file -e "$base_commit^{commit}" 2>/dev/null; }; then
    printf '%s\n' "The Pi's deployed commit is unknown here, so every file is sent."
    full=1
fi

# Files to send: all of them, or those that changed since the Pi's commit, its WIP files and
# this deploy's. Changed files the snapshot no longer holds are left to the manifest step.
if [ "$full" -eq 1 ]; then
    cp "$snapshot_dir/files" "$snapshot_dir/send"
else
    {
        git -C "$repo_dir" -c core.quotePath=false diff --name-only --no-renames "$base_commit" HEAD
        cat "$snapshot_dir/base-wip" "$wip_list"
        printf '%s\n' deploy-version.json
    } | sort -u > "$snapshot_dir/candidates"
    filterLines -xF -f "$snapshot_dir/files" "$snapshot_dir/candidates" > "$snapshot_dir/send"
fi
{
    cat "$snapshot_dir/wip-present"
    printf '%s\n' deploy-version.json
} > "$snapshot_dir/not-from-head"
filterLines -vxF -f "$snapshot_dir/not-from-head" "$snapshot_dir/send" > "$snapshot_dir/from-head"
if [ -s "$snapshot_dir/from-head" ]; then
    # Literal pathspecs, so names with * or ? match only themselves; tar -i reads every archive
    # when xargs splits a long list into several git archive runs.
    sed 's/^/:(literal)/' "$snapshot_dir/from-head" |
        xargs -d '\n' git -C "$repo_dir" archive --format=tar HEAD -- | tar -x -i -C "$site"
fi
while IFS= read -r path; do
    mkdir -p "$site/$(dirname "$path")"
    cp -P "$repo_dir/$path" "$site/$path"
done < "$snapshot_dir/wip-present"

# The site reads this instead of running git on the Pi. A WIP deploy is versioned by its
# deploy time, so the page knows it is newer than the commit underneath it.
git -C "$repo_dir" log -1 --format='%H%n%cI%n%B' HEAD > "$snapshot_dir/commit"
python3 - "$snapshot_dir/commit" "$wip_list" "$site/deploy-version.json" <<'EOF'
import datetime
import json
import sys

commit_text = open(sys.argv[1]).read()
commit, commit_date, message = commit_text.split('\n', 2)
wip = [line for line in open(sys.argv[2]).read().split('\n') if line]
deployed_at = datetime.datetime.now().astimezone().isoformat(timespec='seconds')
version = {'commit': commit, 'commit_date': commit_date, 'message': message.strip(), 'deployed_at': deployed_at,
           'wip': wip, 'version': deployed_at if wip else commit_date}
handle = open(sys.argv[3], 'w')
json.dump(version, handle, indent=2)
handle.write('\n')
handle.close()
EOF
tr '\n' '\0' < "$snapshot_dir/files" > "$site/.deploy-manifest.new"

# tests/deploy-snapshot.py builds the snapshot without contacting the Pi.
if [ -n "${DEPLOY_SNAPSHOT_ONLY-}" ]; then
    mv "$site" "$DEPLOY_SNAPSHOT_ONLY"
    exit 0
fi

if [ "$full" -eq 1 ]; then
    printf 'Comparing all %s files with rpi...\n' "$(wc -l < "$snapshot_dir/files" | tr -d ' ')"
else
    printf 'Sending %s file(s) that differ from the Pi'"'"'s %s...\n' "$(wc -l < "$snapshot_dir/send" | tr -d ' ')" \
        "$(git -C "$repo_dir" log -1 --format='%h' "$base_commit")"
fi
printf '%s\n' 'Uploading the snapshot to rpi...'
(
    rsync_status=0
    rsync -aii --no-times --checksum -e "$ssh_command" --timeout=60 --info=progress2,stats1 \
        --out-format='file %i %b %n' --delay-updates \
        --backup --backup-dir="$backup_dir/replaced-files" \
        "$site/" "rpi:$site_dir/" || rsync_status=$?
    printf '%s\n' "$rsync_status" > "$snapshot_dir/status"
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
    if (item !~ /^[<>ch.][fL]/) next
    name = substr($0, 18)
    sub(/^[^ ]+ /, "", name)
    if (name == ".deploy-manifest.new" || item ~ /^\.[fL] +$/) next
    status = " M"
    color = 31
    if (substr(item, 3) == "+++++++++") {
        status = "A "
        color = 32
    }
    if (use_color) printf "\033[%dm%s\033[0m %s\n", color, status, name
    else printf "%s %s\n", status, name
    fflush()
}'
read -r rsync_status < "$snapshot_dir/status"
if [ "$rsync_status" -ne 0 ]; then
    exit "$rsync_status"
fi

# Files the previous deploy installed that this snapshot no longer has move into the backup.
$ssh_command rpi "cd $site_dir && python3 - '$backup_dir/removed-files'" <<'EOF'
import os
import sys

def readManifest(path):
    if not os.access(path, os.F_OK):
        return set()
    handle = open(path, 'rb')
    names = set(handle.read().split(b'\0')) - {b''}
    handle.close()
    return names

removed_dir = sys.argv[1].encode()
previous = readManifest(b'.deploy-manifest')
current = readManifest(b'.deploy-manifest.new')
for name in sorted(previous - current):
    if not os.path.lexists(name):
        continue
    target = os.path.join(removed_dir, name)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    os.replace(name, target)
    print(' D ' + name.decode(errors='replace'))
os.replace(b'.deploy-manifest.new', b'.deploy-manifest')
EOF

$ssh_command rpi "use_color=$use_color
set -e
cd $site_dir"'
reload_message="Server updated. Reload the site."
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
done <<PROCESSES
$processes
PROCESSES
'

# A committed deploy also publishes the commit: Forgejo first, so the Pi's checkout can fetch it
# and move its git HEAD to the deployed files without touching them, then the other remotes.
# A WIP deploy has nothing new to publish and leaves the Pi's git where it was.
if [ "$wip" -eq 1 ]; then
    exit 0
fi
commit=$(git -C "$repo_dir" rev-parse HEAD)
export GIT_SSH_COMMAND="ssh $ssh_options"
push_status=0
printf '%s\n' 'Pushing to forgejo...'
if git -C "$repo_dir" push forgejo; then
    printf '%s\n' 'Moving the Pi checkout to the deployed commit...'
    if ! $ssh_command rpi "cd $site_dir && GIT_SSH_COMMAND='ssh $ssh_options' git fetch -q origin && git reset -q $commit && git log -1 --format='Pi checkout: %h %s'"; then
        printf '%s\n' 'Could not update the Pi checkout; its files are deployed, only its git is behind.' >&2
        push_status=1
    fi
else
    printf '%s\n' 'Push failed: forgejo. The Pi checkout keeps its old git HEAD.' >&2
    push_status=1
fi
for remote in $(git -C "$repo_dir" remote); do
    if [ "$remote" = forgejo ]; then
        continue
    fi
    printf 'Pushing to %s...\n' "$remote"
    if ! git -C "$repo_dir" push "$remote"; then
        printf 'Push failed: %s\n' "$remote" >&2
        push_status=1
    fi
done
exit "$push_status"
