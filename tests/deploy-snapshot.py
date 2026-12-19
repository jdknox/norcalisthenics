#!/usr/bin/env python3
"""Build deploy snapshots from a throwaway repo and run the Pi-side cleanup locally. Run from the repo root."""

import json
import os
import shutil
import subprocess
import tempfile


fixture = tempfile.TemporaryDirectory(prefix='deploy-snapshot-test-')
repo = fixture.name + '/repo'


def write(path, text):
    os.makedirs(os.path.dirname(repo + '/' + path), exist_ok=True)
    handle = open(repo + '/' + path, 'w')
    handle.write(text)
    handle.close()


def read(path):
    handle = open(path)
    text = handle.read()
    handle.close()
    return text


def git(*args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True)


def snapshot(name, *args, answer=None):
    target = fixture.name + '/' + name
    environment = dict(os.environ, DEPLOY_SNAPSHOT_ONLY=target, TMPDIR=fixture.name)
    result = subprocess.run(['sh', repo + '/deploy.sh', *args], env=environment, capture_output=True, text=True)
    return target, result


def manifest(target):
    return set(read(target + '/.deploy-manifest.new').split('\0')) - {''}


def finishScript():
    # The Pi-side cleanup that deploy.sh sends over ssh.
    text = read('deploy.sh')
    start = text.index("python3 - '$backup_dir/removed-files'\" <<'EOF'\n")
    start = text.index('\n', start) + 1
    return text[start:text.index('\nEOF\n', start)]


def main():
    os.makedirs(repo)
    git('init', '-q')
    git('config', 'user.email', 'test@example.invalid')
    git('config', 'user.name', 'Test')
    shutil.copy('deploy.sh', repo + '/deploy.sh')
    write('site.html', 'committed\n')
    write('old.js', 'old\n')
    write('data/backups/export.tsv', 'private\n')
    write('.agents/notes.md', 'private\n')
    git('add', '-A')
    git('commit', '-q', '-m', 'Site commit')

    # Someone else's edits and new files never leave with a plain deploy.
    write('site.html', 'uncommitted\n')
    write('new.py', 'new\n')
    os.remove(repo + '/old.js')
    target, result = snapshot('plain')
    assert result.returncode == 0, result.stderr
    assert read(target + '/site.html') == 'committed\n' and read(target + '/old.js') == 'old\n'
    assert not os.path.exists(target + '/new.py')
    assert not os.path.exists(target + '/data/backups') and not os.path.exists(target + '/.agents')
    version = json.loads(read(target + '/deploy-version.json'))
    assert version['wip'] == [] and version['version'] == version['commit_date'] and version['message'] == 'Site commit'
    assert manifest(target) == {'deploy.sh', 'site.html', 'old.js', 'deploy-version.json'}

    # --wip PATH overlays only the named files, including new and deleted ones.
    target, result = snapshot('named', '--wip', 'new.py', 'old.js')
    assert result.returncode == 0, result.stderr
    assert read(target + '/site.html') == 'committed\n' and read(target + '/new.py') == 'new\n'
    assert not os.path.exists(target + '/old.js')
    version = json.loads(read(target + '/deploy-version.json'))
    assert version['wip'] == ['new.py', 'old.js'] and version['version'] == version['deployed_at']

    target, result = snapshot('private', '--wip', 'data/backups/export.tsv')
    assert result.returncode == 2 and 'stays on this machine' in result.stderr
    target, result = snapshot('missing', '--wip', 'nowhere.txt')
    assert result.returncode == 2 and 'No such file' in result.stderr

    # The Pi moves files the last deploy installed, and only those, into the backup.
    pi = fixture.name + '/pi'
    os.makedirs(pi + '/data')
    for name, text in (('site.html', 'a'), ('old.js', 'b'), ('data/shared-storage.json', 'live')):
        handle = open(pi + '/' + name, 'w')
        handle.write(text)
        handle.close()
    handle = open(pi + '/.deploy-manifest', 'wb')
    handle.write(b'site.html\0old.js\0')
    handle.close()
    shutil.copy(fixture.name + '/named/.deploy-manifest.new', pi + '/.deploy-manifest.new')
    removed = fixture.name + '/backup/removed-files'
    result = subprocess.run(['python3', '-', removed], input=finishScript(), cwd=pi, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert not os.path.exists(pi + '/old.js') and read(removed + '/old.js') == 'b'
    assert read(pi + '/site.html') == 'a' and read(pi + '/data/shared-storage.json') == 'live'
    assert not os.path.exists(pi + '/.deploy-manifest.new') and 'new.py' in read(pi + '/.deploy-manifest')
    print('PASS: committed-only snapshots, named WIP overlays, refused paths, versions and Pi-side cleanup')


main()
