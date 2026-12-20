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


def snapshot(name, *args, base=None):
    # base is the deploy-version.json the Pi would report; without it every file is sent.
    target = fixture.name + '/' + name
    environment = dict(os.environ, DEPLOY_SNAPSHOT_ONLY=target, TMPDIR=fixture.name)
    if base != None:
        base_path = fixture.name + '/' + name + '-base.json'
        handle = open(base_path, 'w')
        json.dump(base, handle)
        handle.close()
        environment['DEPLOY_BASE_VERSION'] = base_path
    result = subprocess.run(['sh', repo + '/deploy.sh', *args], env=environment, capture_output=True, text=True)
    return target, result


def head():
    return subprocess.run(['git', '-C', repo, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()


def sent(target):
    names = set()
    for directory, subdirectories, files in os.walk(target):
        for name in files:
            names.add(os.path.relpath(directory + '/' + name, target))
    return names - {'.deploy-manifest.new'}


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
    write('star*.txt', 'literal\n')
    write('stars.txt', 'other\n')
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
    assert manifest(target) == {'deploy.sh', 'site.html', 'old.js', 'star*.txt', 'stars.txt', 'deploy-version.json'}
    assert sent(target) == manifest(target)
    first = head()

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

    # Against the Pi's commit, only files changed since then are sent; the manifest still lists them all.
    git('checkout', '-q', '--', '.')
    os.remove(repo + '/new.py')
    write('site.html', 'second\n')
    write('lib.js', 'lib\n')
    os.remove(repo + '/old.js')
    git('add', '-A')
    git('commit', '-q', '-m', 'Second commit')
    target, result = snapshot('changed', base={'commit': first, 'wip': []})
    assert result.returncode == 0, result.stderr
    assert sent(target) == {'site.html', 'lib.js', 'deploy-version.json'}, sent(target)
    assert read(target + '/site.html') == 'second\n'
    assert manifest(target) == {'deploy.sh', 'site.html', 'lib.js', 'star*.txt', 'stars.txt', 'deploy-version.json'}

    # The Pi's last WIP files are sent again from HEAD, and its new WIP file drops out of the manifest.
    second = head()
    target, result = snapshot('after-wip', base={'commit': second, 'wip': ['site.html', 'scratch.js', 'star*.txt']})
    assert result.returncode == 0, result.stderr
    assert sent(target) == {'site.html', 'star*.txt', 'deploy-version.json'}, sent(target)
    assert 'scratch.js' not in manifest(target)

    # A WIP deploy on an up-to-date Pi sends only the named files.
    write('lib.js', 'lib wip\n')
    target, result = snapshot('small-wip', '--wip', 'lib.js', base={'commit': second, 'wip': []})
    assert result.returncode == 0, result.stderr
    assert sent(target) == {'lib.js', 'deploy-version.json'} and read(target + '/lib.js') == 'lib wip\n'

    # An unknown commit on the Pi, or --full, sends every file.
    target, result = snapshot('unknown', base={'commit': '0'*40, 'wip': []})
    assert result.returncode == 0 and sent(target) == manifest(target) and 'every file' in result.stdout
    target, result = snapshot('full', '--full', base={'commit': second, 'wip': []})
    assert result.returncode == 0 and sent(target) == manifest(target)
    print('PASS: committed-only snapshots, named WIP overlays, refused paths, versions, changes since the Pi\'s commit and Pi-side cleanup')


main()
