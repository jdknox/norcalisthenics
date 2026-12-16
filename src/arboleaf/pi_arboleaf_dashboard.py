#!/usr/bin/env python3
import http.server
import json
import os
import threading
import time

import arboreader
import cs10e_probe
import water

source_dir = __file__.rsplit('/', 1)[0]
LIVE_SECONDS = 3
# Labels the dashboard can set for the CS10E logger's context column ('' clears it). The
# 'reference' context comes from the impedance reference picked on the protein site instead.
CS10E_CONTEXTS = ('pre_workout', 'post_workout', 'night_reference', 'test', '')


def readContext():
    context = cs10e_probe.currentContext()
    if context == '':
        return {'context': '', 'expires_at': None}
    return {'context': context, 'expires_at': os.path.getmtime(cs10e_probe.context_path) + cs10e_probe.CONTEXT_SECONDS}


WATER_SEND_SECONDS = 5
water_status = {'send_error': ''}
water_summary_cache = {'key': None, 'summary': None}


def sendWaterForever():
    # Sends the logger's sips and the dashboard's session events to the protein site, retrying
    # every WATER_SEND_SECONDS while it is unreachable.
    while True:
        before = water_status['send_error']
        try:
            water_status['send_error'] = water.sendOutbox()
        except (OSError, ValueError) as error:
            water_status['send_error'] = str(error)
        # Logged when it changes, not on every retry.
        if water_status['send_error'] != before:
            print('water: ' + (water_status['send_error'] or 'all events sent'), flush=True)
        time.sleep(WATER_SEND_SECONDS)


def readWater():
    session = water.readSession()
    summary = None
    if session != None:
        # The status is polled 4 times a second; re-read the event log only when it grows.
        size = os.path.getsize(water.events_path) if os.access(water.events_path, os.F_OK) else 0
        key = (session['session_id'], size)
        if water_summary_cache['key'] != key:
            water_summary_cache['key'] = key
            water_summary_cache['summary'] = water.sessionSummary(session['session_id'])
        summary = water_summary_cache['summary']
    return {'session': session, 'summary': summary, 'unsent': water.unsentCount(), 'send_error': water_status['send_error']}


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
        state = {'live': False, 'connected': False, 'held': False, 'grams': None, 'grams_sd': None, 'hold_start': None, 'sample_time': None,
                 'battery_percent': None, 'battery_time': None,
                 'timeout_sent_at': None, 'keep_alive_paused': False, 'error': '', 'history': [], 'live_values': []}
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
    state['water'] = readWater()
    return state


def getRequest(handler):
    path = handler.path.split('?', 1)[0]
    if path == '/api/status':
        return sendJson(handler, 200, readState())
    if path == '/api/cs10e':
        step_ons = cs10e_probe.readStepOns(cs10e_probe.STEP_ON_PATH, time.strftime('%Y-%m-%d'))
        # Measurements with zeros lost contact; the protein site flags them, the mean here skips them.
        readings = [step_on for step_on in step_ons if step_on['ohms'] and all(step_on['ohms'])]
        return sendJson(handler, 200, {'channels': list(cs10e_probe.CHANNEL_NAMES), 'readings': readings})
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


def postWater(handler):
    length = handler.headers.get('Content-Length')
    if length == None or not length.isdecimal() or int(length) > 256:
        return sendJson(handler, 400, {'error': 'Water body must be at most 256 bytes.'})
    try:
        body = json.loads(handler.rfile.read(int(length)))
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get('action') not in ('start', 'end'):
        return sendJson(handler, 400, {'error': 'Body must be {"action": "start" or "end"}.'})
    if body['action'] == 'start':
        water.startSession()
    else:
        water.endSession()
    return sendJson(handler, 202, readWater())


def postRequest(handler):
    # A custom header keeps cross-origin forms from changing the scale connection.
    if handler.headers.get('X-Arboleaf-Control') != 'dashboard':
        return sendJson(handler, 403, {'error': 'Dashboard control header required.'})
    if handler.path == '/api/timeout':
        return postTimeout(handler)
    if handler.path == '/api/context':
        return postContext(handler)
    if handler.path == '/api/water':
        return postWater(handler)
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
    sender = threading.Thread(target=sendWaterForever, daemon=True)
    sender.start()
    print(f'Kitchen scale dashboard: http://{host}:{port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
