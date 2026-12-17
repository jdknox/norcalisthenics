import os
import stat
import subprocess
import sys


def gitOutput(*args, data=None):
    return subprocess.check_output(['git', '--no-optional-locks', '--literal-pathspecs', *args], input=data)


def treeEntries(manifest):
    entries = {}
    for record in manifest.split(b'\0')[:-1]:
        fields, path = record.split(b'\t', 1)
        mode, _, oid = fields.split()
        entries[path] = (mode, oid)
    return entries


def affectedPaths(target):
    head = treeEntries(gitOutput('ls-tree', '-r', '-z', 'HEAD'))
    incoming = {path for path in head.keys() | target.keys() if head.get(path) != target.get(path)}
    scope = set(incoming)
    directories = {b'': True}
    for path in incoming:
        parent = b''
        for part in path.split(b'/')[:-1]:
            prefix = parent + b'/' + part if parent else part
            if prefix not in directories:
                exists = part in os.listdir(parent or b'.')
                directories[prefix] = exists and stat.S_ISDIR(os.lstat(prefix).st_mode)
                if exists and not directories[prefix]:
                    scope.add(prefix)
            if not directories[prefix]:
                break
            parent = prefix
    return sorted(scope)


def indexEntries(paths):
    entries = {}
    for record in gitOutput('ls-files', '--stage', '-z', '--', *paths).split(b'\0')[:-1]:
        fields, path = record.split(b'\t', 1)
        mode, oid, stage = fields.split()
        if stage == b'0':
            entries[path] = (mode, oid)
    return entries


def workingEntry(path, status):
    if b'D' in status:
        return None
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode):
        oid = gitOutput('hash-object', '--stdin', data=os.readlink(path))
        return (b'120000', oid.strip())
    if stat.S_ISREG(mode):
        oid = gitOutput('hash-object', '--no-filters', '--', path)
        return (b'100755' if mode & stat.S_IXUSR else b'100644', oid.strip())
    return ()


def main():
    target = treeEntries(sys.stdin.buffer.read())
    paths = affectedPaths(target)
    if not paths:
        return 0
    status = gitOutput('status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all',
                       '--ignored=matching', '--', *paths)
    if not status:
        return 0
    index = indexEntries(paths)
    tracked = []
    untracked = []
    mismatches = []
    for record in status.split(b'\0')[:-1]:
        flags, path = record[:2], record[3:]
        expected = target.get(path)
        if flags in (b'!!', b'DD', b'AU', b'UD', b'UA', b'DU', b'AA', b'UU'):
            mismatches.append(path)
            continue
        if flags != b'??' and flags[0:1] != b' ' and index.get(path) != expected:
            mismatches.append(path)
            continue
        if workingEntry(path, flags) != expected:
            mismatches.append(path)
            continue
        if flags == b'??':
            untracked.append(path)
        else:
            tracked.append(path)

    if mismatches:
        print('Deploy refused: these Pi paths do not match the local commit. Nothing changed on the Pi.', file=sys.stderr)
        for path in mismatches:
            print(f'    {os.fsdecode(path)!r}', file=sys.stderr)
        print('hint: If these files match your local working copies, commit them locally and rerun ./deploy.sh --git -f.', file=sys.stderr)
        return 1

    if tracked:
        subprocess.run(['git', '--literal-pathspecs', 'stash', 'push', '-m',
                        'Matching Pi changes before deploy', '--', *tracked], check=True)
    for path in untracked:
        os.unlink(path)
        print(f'Removed matching untracked file: {os.fsdecode(path)!r}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
