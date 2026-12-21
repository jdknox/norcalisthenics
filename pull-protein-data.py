#!/usr/bin/env python3
"""Pull the Pi's protein site data and import it into the local server, as the site's Import does.

Usage: pull-protein-data.py [--replace] [--check] [--host HOST] [--local URL] [--chrome PATH]

The Pi's storage and scale logs are copied into a temporary server, whose page builds the same
TSV backup the site exports. The local page (default http://localhost:8010) then imports that
backup with its own Import code and prints the same preview the Import panel shows. Merge is the
default; --replace replaces everything. --check prints the preview and changes nothing.
"""

import argparse
import glob
import http.client
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import urllib.parse


PI_STORAGE = 'dev/norcalisthenics/data/shared-storage.json'
PI_RESTORED_SCALE = 'dev/norcalisthenics/data/restored-scale'
PI_SCALE_LOGS = '.local/share/norcalisthenics/bia/*.csv'
WAIT_SECONDS = 60


def parseArguments():
    parser = argparse.ArgumentParser(description='Pull the Pi protein data and import it into the local server.')
    parser.add_argument('--replace', action='store_true', help='replace everything instead of merging')
    parser.add_argument('--check', action='store_true', help='print the import preview without changing anything')
    parser.add_argument('--host', default='rpi', help='Pi ssh host (default rpi)')
    parser.add_argument('--local', default='http://localhost:8010', help='local server (default http://localhost:8010)')
    parser.add_argument('--chrome', default='', help='Chromium executable (default: the newest Playwright Chromium)')
    return parser.parse_args()


def findChrome(chrome):
    if chrome:
        return chrome
    matches = sorted(glob.glob(os.path.expanduser('~/.cache/ms-playwright/chromium-*/chrome-linux/chrome')))
    if not matches:
        sys.exit('No Chromium found; pass --chrome PATH.')
    return matches[-1]


def checkLocalServer(local):
    url = urllib.parse.urlsplit(local)
    connection = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=5)
    try:
        connection.request('GET', '/protein-loadout.html')
        status = connection.getresponse().status
    except OSError as error:
        sys.exit(f'The local server at {local} is not reachable ({error}). Start shared-server.py first.')
    connection.close()
    if status != 200:
        sys.exit(f'The local server at {local} answered {status} for /protein-loadout.html.')


def pullPiData(host, directory):
    subprocess.run(['rsync', '-a', f'{host}:{PI_STORAGE}', directory + '/storage.json'], check=True)
    subprocess.run(['rsync', '-a', f'{host}:{PI_SCALE_LOGS}', directory + '/'], check=True)
    # Scale rows restored from an earlier backup live beside the storage file.
    restored = subprocess.run(['ssh', host, f'test -d {PI_RESTORED_SCALE}'])
    if restored.returncode == 0:
        subprocess.run(['rsync', '-a', f'{host}:{PI_RESTORED_SCALE}', directory + '/'], check=True)


def waitFor(harness, browser, session, expression, what):
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if harness['evaluate'](browser, session, f'Boolean({expression})'):
            return
        time.sleep(0.2)
    sys.exit(f'Timed out waiting for {what}.')


def openPage(harness, browser, url):
    target = harness['cdp'](browser, 'Target.createTarget', {'url':'about:blank'})['result']['targetId']
    session = harness['cdp'](browser, 'Target.attachToTarget', {'targetId':target, 'flatten':True})['result']['sessionId']
    harness['cdp'](browser, 'Page.navigate', {'url':url}, session)
    return session


def buildPiBackup(harness, browser, port):
    session = openPage(harness, browser, f'http://127.0.0.1:{port}/protein-loadout.html')
    waitFor(harness, browser, session, "typeof g_load_in_flight != 'undefined' && !g_load_in_flight && !g_sync_in_flight",
            'the Pi copy to load')
    harness['evaluate'](browser, session, 'refreshBodyCompEstimates(); refreshWatchSteps(); refreshScaleBackup();')
    waitFor(harness, browser, session, '''g_scale_backup_fresh && !g_scale_backup_pending && !g_watch_steps_request_pending &&
      !g_body_comp_request_pending && !g_body_comp_daily_request_pending''', 'the Pi copy\'s backup data')
    backup = harness['evaluate'](browser, session, 'buildBackupTSV()')
    if not backup or backup.get('error'):
        sys.exit('Could not build the Pi backup: ' + str(backup and backup.get('error')))
    return backup['text']


def reportLineText(pieces, color):
    # Each piece carries the page's computed color, 'rgb(r, g, b)', shown here as a 24-bit terminal color.
    texts = [piece['text'] for piece in pieces]
    texts[0] = texts[0].lstrip()
    texts[-1] = texts[-1].rstrip()
    line = ''
    for piece, text in zip(pieces, texts):
        if not color or not text:
            line += text
            continue
        red, green, blue = piece['color'][piece['color'].index('(') + 1:-1].split(',')[:3]
        weight = '1;' if piece['bold'] else ''
        line += f'\033[{weight}38;2;{red.strip()};{green.strip()};{blue.strip()}m{text}\033[0m'
    return line


def importBackup(harness, browser, local, text, mode, check):
    session = openPage(harness, browser, local.rstrip('/') + '/protein-loadout.html')
    waitFor(harness, browser, session, "typeof g_load_in_flight != 'undefined' && !g_load_in_flight && !g_sync_in_flight",
            'the local site to load')
    report = harness['evaluate'](browser, session, f'''(function previewImport()
    {{
      g_import_text = {json.dumps(text)};
      parseImportText();
      if (!g_import_pending) return {{error:g_import_status}};
      // Lay the preview out with the page's styles so each piece of text reports its own color.
      let box = document.createElement('div');
      box.innerHTML = renderImportPreview({json.dumps(mode)});
      document.body.append(box);
      let lines = [];
      for (let row of box.querySelector('.import-preview').children)
      {{
        let pieces = [];
        let walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
        while (walker.nextNode())
        {{
          let style = getComputedStyle(walker.currentNode.parentElement);
          let text = walker.currentNode.textContent.replace(/\\s+/g, ' ');
          if (style.textTransform == 'uppercase') text = text.toUpperCase();
          pieces.push({{text, color:style.color, bold:Number(style.fontWeight) >= 600}});
        }}
        lines.push(pieces);
      }}
      box.remove();
      return {{lines}};
    }})()''')
    if not report or report.get('error') is not None:
        sys.exit('Import refused: ' + str(report and report.get('error')))
    color = sys.stdout.isatty() and not os.environ.get('NO_COLOR')
    for pieces in report['lines']:
        print('  ' + reportLineText(pieces, color))
    if check:
        harness['evaluate'](browser, session, 'cancelImport()')
        print('Check only: nothing was changed.')
        return
    apply = 'applyReplaceImport' if mode == 'replace' else 'applyMergeImport'
    harness['evaluate'](browser, session, apply + '()')
    waitFor(harness, browser, session, '!g_import_pending && !g_scale_restores.length && !g_sync_in_flight && !readUnsyncedFlag()',
            'the local server to save the import')
    print(harness['evaluate'](browser, session, 'g_import_status'))


def main():
    arguments = parseArguments()
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    chrome = findChrome(arguments.chrome)
    checkLocalServer(arguments.local)
    mode = 'replace' if arguments.replace else 'merge'
    print(f'{"Replace" if arguments.replace else "Merge"} import from {arguments.host} into {arguments.local}'
          f'{" (check only)" if arguments.check else ""}')

    # The test harness already serves a data directory and drives Chromium over its debugging pipe.
    harness = runpy.run_path('tests/protein-offline-cache.py')
    scratch = tempfile.TemporaryDirectory(prefix='pull-protein-data-')
    pullPiData(arguments.host, scratch.name)
    server, port = harness['startServer'](0, scratch.name)
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + scratch.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        text = buildPiBackup(harness, browser, port)
        importBackup(harness, browser, arguments.local, text, mode, arguments.check)
    finally:
        harness['stopProcess'](browser)
        harness['stopProcess'](server)
        scratch.cleanup()


if __name__ == '__main__':
    main()
