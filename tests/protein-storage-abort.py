"""Run from the repo root with python3 tests/protein-storage-abort.py /path/to/chrome."""

import atexit
import json
import runpy
import subprocess
import sys
import tempfile


def main(chrome):
    harness = runpy.run_path('tests/protein-offline-cache.py')
    cdp = harness['cdp']
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    fixture = tempfile.TemporaryDirectory(prefix='protein-abort-test-')
    atexit.register(fixture.cleanup)
    handle = open(fixture.name + '/storage.json', 'w', encoding='utf-8')
    json.dump({'protein-loadout:v1':{'foods':[], 'scoop_items':[], 'log':{}}}, handle)
    handle.close()
    server, port = harness['startServer'](0, fixture.name)
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = cdp(browser, 'Target.createTarget', {'url':'about:blank'})['result']['targetId']
    session = cdp(browser, 'Target.attachToTarget', {'targetId':target, 'flatten':True})['result']['sessionId']
    cdp(browser, 'Page.navigate', {'url':f'http://127.0.0.1:{port}/protein-loadout.html'}, session)
    waitFor(browser, session, '!g_load_in_flight && !g_sync_in_flight && document.querySelector(".site-version")')

    # An interrupted storage request must release the load so sync can retry instead of hanging.
    evaluate(browser, session, '''(function abortNextStorageRequest()
    {
      let open = XMLHttpRequest.prototype.open;
      let send = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function recordingOpen(method, url)
      {
        this.test_url = url;
        return open.apply(this, arguments);
      };
      XMLHttpRequest.prototype.send = function abortingSend(body)
      {
        send.call(this, body);
        if (!String(this.test_url).startsWith('/api/storage?key=protein-loadout')) return;
        XMLHttpRequest.prototype.open = open;
        XMLHttpRequest.prototype.send = send;
        this.abort();
      };
      g_tab_sync_pending = false;
      load();
    })()''')
    waitFor(browser, session, '!g_load_in_flight && g_sync_failed')
    assert 'storage GET was interrupted' in evaluate(browser, session, 'g_sync_error_detail')
    evaluate(browser, session, 'retrySync()')
    waitFor(browser, session, '!g_load_in_flight && !g_sync_in_flight && !g_sync_failed')
    print('PASS: an interrupted storage load reports a sync failure and recovers on retry')


if __name__ == '__main__':
    main(sys.argv[1])
