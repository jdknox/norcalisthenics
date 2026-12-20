"""Run from the repo root with python3 tests/arboleaf-dashboard-inventory.py /path/to/chrome."""

import atexit
import http.server
import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading


fixture = tempfile.TemporaryDirectory(prefix='dashboard-inventory-test-')
atexit.register(fixture.cleanup)
os.environ['ARBOLEAF_STATE_DIR'] = fixture.name
sys.path.insert(0, 'src/arboleaf')
import containers


def readScale():
    return {'connected': False}


def sendBody(handler, code, body, kind):
    handler.send_response(code)
    handler.send_header('Content-Type', kind)
    handler.send_header('Content-Length', str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def answerGet(handler):
    if handler.path == '/api/containers':
        return sendBody(handler, 200, json.dumps({'containers': containers.inventory()}).encode(), 'application/json')
    if handler.path == '/':
        handle = open('src/arboleaf/dashboard.html', 'rb')
        page = handle.read()
        handle.close()
        return sendBody(handler, 200, page, 'text/html')
    return sendBody(handler, 404, b'', 'text/plain')


def answerPost(handler):
    # The dashboard's own POST handler, minus the scale.
    body = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
    if handler.path != '/api/containers' or handler.headers.get('X-Arboleaf-Control') != 'dashboard':
        return sendBody(handler, 403, b'{}', 'application/json')
    code, reply = containers.applyContainerControl(body, readScale)
    return sendBody(handler, code, json.dumps(reply).encode(), 'application/json')


def quiet(handler, *arguments):
    return


# The standard-library HTTP server requires a handler subclass; it stands in for the Pi dashboard.
class FakeDashboard(http.server.BaseHTTPRequestHandler):
    do_GET = answerGet
    do_POST = answerPost
    log_message = quiet


def addRow(kind, **fields):
    fields['kind'] = kind
    fields['tag'] = '04:aa'
    return containers.appendLedger(fields)


def main(chrome):
    addRow('pair', item_key='water1', name='Water', note='glass flask', empty_g='348.0')
    addRow('reading', item_key='water1', scale_g='348.1', base_g='0', gross_g='348.1', hold_start='1')
    bad = addRow('reading', item_key='water1', scale_g='353.5', base_g='348.1', gross_g='5.4', hold_start='2')
    server = http.server.HTTPServer(('127.0.0.1', 0), FakeDashboard)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    harness = runpy.run_path('tests/protein-offline-cache.py')
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = harness['cdp'](browser, 'Target.createTarget', {'url':'about:blank'})['result']['targetId']
    session = harness['cdp'](browser, 'Target.attachToTarget', {'targetId':target, 'flatten':True})['result']['sessionId']
    harness['cdp'](browser, 'Page.navigate', {'url':f'http://127.0.0.1:{server.server_address[1]}/'}, session)

    # The summary shows the name and latest net weight; the history lists both readings and the pairing.
    waitFor(browser, session, 'document.querySelectorAll("#inventory tr").length == 3')
    summary = evaluate(browser, session, 'document.querySelector("#inventory summary").textContent')
    assert summary.startswith('Water (glass flask)') and summary.endswith('-342.6 g net'), summary
    # Use shows blue and a fill yellow, like the protein site.
    assert evaluate(browser, session, 'document.querySelector("#inventory td.used").textContent') == '-342.7 g'

    # The first press asks for confirmation; the second voids the reading.
    button = '#inventory button[data-id="' + bad['id'] + '"]'
    evaluate(browser, session, 'document.querySelector(\'' + button + '\').click()')
    assert evaluate(browser, session, 'document.querySelector(\'' + button + '\').textContent') == 'Confirm void'
    assert not [row for row in containers.readLedger() if row['kind'] == 'void']
    evaluate(browser, session, 'document.querySelector(\'' + button + '\').click()')
    waitFor(browser, session, 'document.querySelectorAll("#inventory tr.voided").length == 1 && !document.querySelector(\'' + button + '\')')
    assert [row['ref_id'] for row in containers.readLedger() if row['kind'] == 'void'] == [bad['id']]
    assert evaluate(browser, session, 'document.querySelector("#inventory summary").textContent').endswith('0.1 g net')
    print('PASS: dashboard inventory names, histories and confirmed voids')


if __name__ == '__main__':
    main(sys.argv[1])
