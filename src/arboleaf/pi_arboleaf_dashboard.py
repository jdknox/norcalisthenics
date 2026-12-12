#!/usr/bin/env python3
import csv
import http.server
import json
import os
import time

import arboreader
import cs10e_probe

source_dir = __file__.rsplit('/', 1)[0]
LIVE_SECONDS = 3
# Labels the dashboard can set for the CS10E logger's context column ('' clears it).
CS10E_CONTEXTS = ('morning', 'pre-workout', 'post-workout', 'rest-day', '')


def readCs10eToday():
    # Each logger start writes a new file, so today's readings can sit in yesterday's file. The
    # scale resends stored (B4) records, sometimes with a slightly different time; identical
    # impedances mean the same measurement.
    today = time.strftime('%Y-%m-%d')
    yesterday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
    directory = os.path.dirname(cs10e_probe.record_path)
    readings = {}
    for name in sorted(os.listdir(directory)):
        if not name.startswith('cs10e-') or not name.endswith('.csv') or name.endswith('-weights.csv'):
            continue
        if name[6:16] < yesterday:
            continue
        handle = open(os.path.join(directory, name), newline='')
        for row in csv.DictReader(handle):
            if not (row.get('measured_at') or '').startswith(today):
                continue
            try:
                ohms = [float(row[channel]) for channel in cs10e_probe.CHANNEL_NAMES]
                weight = float(row['weight_kg'])
            except (KeyError, TypeError, ValueError):
                continue
            key = tuple(ohms)
            if key not in readings:
                readings[key] = {'measured_at': row['measured_at'], 'source': row['source'], 'weight_kg': weight, 'ohms': ohms, 'context': row.get('context') or '', 'notes': row.get('notes') or ''}
        handle.close()
    return {'channels': list(cs10e_probe.CHANNEL_NAMES), 'readings': sorted(readings.values(), key=lambda reading: reading['measured_at'])}


def readContext():
    context = cs10e_probe.currentContext()
    if context == '':
        return {'context': '', 'expires_at': None}
    return {'context': context, 'expires_at': os.path.getmtime(cs10e_probe.context_path) + cs10e_probe.CONTEXT_SECONDS}


def sendResponse(handler, code, body, content_type):
    handler.send_response(code)
    handler.send_header('Content-Type', content_type)
    handler.send_header('Content-Length', str(len(body)))
    handler.send_header('Cache-Control', 'no-store')
    handler.end_headers()
    handler.wfile.write(body)


def sendJson(handler, code, value):
    sendResponse(handler, code, json.dumps(value).encode(), 'application/json')


def readState():
    if not os.access(arboreader.state_path, os.F_OK):
        state = {'live': False, 'connected': False, 'held': False, 'grams': None, 'sample_time': None, 'error': '', 'history': [], 'live_values': []}
    else:
        handle = open(arboreader.state_path)
        state = json.load(handle)
        handle.close()
        state['live'] = time.time() - state['updated_at'] < LIVE_SECONDS
    # What the controls last asked for; 'held' and each frame's timeout_seconds show the scale catching up.
    state['connect_wanted'] = arboreader.connectWanted()
    settings = arboreader.readSettings()
    state['timeout_seconds'] = settings['timeout_seconds']
    state['keep_alive'] = settings['keep_alive']
    state['cs10e'] = readContext()
    return state


def getRequest(handler):
    path = handler.path.split('?', 1)[0]
    if path == '/api/status':
        return sendJson(handler, 200, readState())
    if path == '/api/cs10e':
        return sendJson(handler, 200, readCs10eToday())
    if path != '/':
        return sendResponse(handler, 404, b'Not found.', 'text/plain; charset=utf-8')
    handle = open(f'{source_dir}/dashboard.html', 'rb')
    body = handle.read()
    handle.close()
    return sendResponse(handler, 200, body, 'text/html; charset=utf-8')


def postTimeout(handler):
    length = handler.headers.get('Content-Length')
    if length == None or not length.isdecimal() or int(length) > 256:
        return sendJson(handler, 400, {'error': 'Timeout body must be at most 256 bytes.'})
    try:
        body = json.loads(handler.rfile.read(int(length)))
    except ValueError:
        body = None
    error = {'error': f'Body must be {{"seconds": {arboreader.MIN_TIMEOUT_SECONDS} to {arboreader.MAX_TIMEOUT_SECONDS}, "keep_alive": true or false}}.'}
    if not isinstance(body, dict) or type(body.get('seconds')) != int or type(body.get('keep_alive')) != bool:
        return sendJson(handler, 400, error)
    if not arboreader.MIN_TIMEOUT_SECONDS <= body['seconds'] <= arboreader.MAX_TIMEOUT_SECONDS:
        return sendJson(handler, 400, error)
    arboreader.writeSettings(body['seconds'], body['keep_alive'])
    return sendJson(handler, 202, {'timeout_seconds': body['seconds'], 'keep_alive': body['keep_alive']})


def postContext(handler):
    length = handler.headers.get('Content-Length')
    if length == None or not length.isdecimal() or int(length) > 256:
        return sendJson(handler, 400, {'error': 'Context body must be at most 256 bytes.'})
    try:
        body = json.loads(handler.rfile.read(int(length)))
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get('context') not in CS10E_CONTEXTS:
        return sendJson(handler, 400, {'error': f'Body must be {{"context": one of {list(CS10E_CONTEXTS)}}}.'})
    if body['context'] == '':
        if os.access(cs10e_probe.context_path, os.F_OK):
            os.remove(cs10e_probe.context_path)
    else:
        temporary_path = cs10e_probe.context_path + '.tmp'
        handle = open(temporary_path, 'w')
        handle.write(body['context'] + '\n')
        handle.close()
        os.replace(temporary_path, cs10e_probe.context_path)
    return sendJson(handler, 202, readContext())


def postRequest(handler):
    # A custom header keeps cross-origin forms from changing the scale connection.
    if handler.headers.get('X-Arboleaf-Control') != 'dashboard':
        return sendJson(handler, 403, {'error': 'Dashboard control header required.'})
    if handler.path == '/api/timeout':
        return postTimeout(handler)
    if handler.path == '/api/context':
        return postContext(handler)
    actions = {'/api/connect': True, '/api/disconnect': False}
    if handler.path not in actions:
        return sendJson(handler, 404, {'error': 'Not found.'})
    connect = actions[handler.path]
    arboreader.writeControl(connect)
    return sendJson(handler, 202, {'connect': connect})


def logRequest(handler, code='-', size='-'):
    if handler.path in ('/api/status', '/api/cs10e') and code == 200:
        return
    http.server.BaseHTTPRequestHandler.log_request(handler, code, size)


# The standard-library HTTP server requires a handler subclass; routing stays procedural.
class DashboardHandler(http.server.BaseHTTPRequestHandler):
    # Browsers can pre-open idle sockets; never let one block all other requests.
    timeout = 0.5
    do_GET = getRequest
    do_POST = postRequest
    log_request = logRequest


def main():
    host = os.environ.get('ARBOLEAF_DASHBOARD_HOST', '0.0.0.0')
    port = int(os.environ.get('ARBOLEAF_DASHBOARD_PORT', '8012'))
    server = http.server.HTTPServer((host, port), DashboardHandler)
    print(f'Kitchen scale dashboard: http://{host}:{port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
