#!/usr/bin/env python3
import http.server
import json
import os
import threading
import time
import urllib.parse

import arboreader
import containers
import cs10e_probe
import desk_water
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


# The CK10G's Battery Level always reads 100%, even seconds before it shows "Lo" and powers off,
# and no frame bit changes either. The dashboard estimates the charge from the time since the
# charger was unplugged instead. Measured runtime on 2026-12-18, kept on by keep-alive: unplugged
# 10:58:26, "Lo" and off 13:25:40.
BATTERY_RUNTIME_SECONDS = 8834
battery_path = os.path.expanduser('~/.local/state/norcalisthenics-arboleaf/battery.json')


def readBattery():
    unplugged_at = None
    if os.access(battery_path, os.F_OK):
        handle = open(battery_path)
        unplugged_at = json.load(handle)['unplugged_at']
        handle.close()
    return {'unplugged_at': unplugged_at, 'runtime_seconds': BATTERY_RUNTIME_SECONDS}


WATER_SEND_SECONDS = 5
water_status = {'send_error': ''}
water_sessions_cache = {'key': None, 'sessions': []}


def sendWaterForever():
    # Sends the logger's sips to the protein site, retrying
    # every WATER_SEND_SECONDS while it is unreachable.
    while True:
        before = water_status['send_error']
        try:
            water_status['send_error'] = water.sendOutbox()
        except (OSError, ValueError) as error:
            water_status['send_error'] = str(error)
        # Logged when it changes, not on every retry.
        if water_status['send_error'] != before:
            print('water: ' + (water_status['send_error'] or 'all sips sent'), flush=True)
        time.sleep(WATER_SEND_SECONDS)


def localDate(seconds):
    return time.strftime('%Y-%m-%d', time.localtime(seconds))


def fileSize(path):
    return os.path.getsize(path) if os.access(path, os.F_OK) else -1


def savedSips(dates):
    # (hold start, mL) for every sip in the logger's hold files for these dates.
    sips = []
    for date in dates:
        for row in water.readRows(f'{arboreader.holds_dir}/holds-{date}.csv')[1:]:
            if row[5]:
                sips.append((water.parseIsoTime(row[0]), float(row[5])))
    return sips


def sessionDates(sessions):
    # Every local date the sessions span, for finding their sips in the hold files.
    dates = set()
    for session in sessions:
        day = session['started_at']
        while localDate(day) <= localDate(session['ended_at'] or time.time()):
            dates.add(localDate(day))
            day += 86400
    return sorted(dates)


def sessionRows(sessions, sips):
    # Each session's times, sip count and volume.
    rows = []
    for session in sessions:
        ended_at = session['ended_at'] or float('inf')
        volumes = [ml for start, ml in sips if session['started_at'] <= start <= ended_at]
        if session['manual_ml']:
            volumes.append(session['manual_ml'])
        rows.append({'started_at': session['started_at'], 'ended_at': session['ended_at'],
                     'sips': len(volumes), 'total_ml': round(sum(volumes), 1)})
    return rows


def waterSessionsOn(date):
    # Sessions that overlap a past local date (YYYY-MM-DD), for the dashboard's day view.
    day_start = time.mktime(time.strptime(date, '%Y-%m-%d'))
    day_end = time.mktime(time.strptime(localDate(day_start + 36*3600), '%Y-%m-%d'))
    sessions = [session for session in water.readSessions()
                if session['started_at'] < day_end and (session['ended_at'] == None or session['ended_at'] >= day_start)]
    return sessionRows(sessions, savedSips(sessionDates(sessions)))


def readWater(history=None):
    # One row per session that ended today or is still open.
    # Sips come from the saved holds and the hold still in progress.
    sessions = [session for session in water.readSessions()
                if session['ended_at'] == None or localDate(session['ended_at']) == localDate(time.time())]
    dates = sessionDates(sessions)
    current = history[-1] if history else None
    current_sip = (current['start'], current['sip_ml']) if current and not current.get('closed') and current.get('sip_id') else None
    # The status is polled 4 times a second; recount only when a file grows or the current hold changes.
    key = (fileSize(water.sessions_path), tuple((date, fileSize(f'{arboreader.holds_dir}/holds-{date}.csv')) for date in dates), current_sip)
    if water_sessions_cache['key'] != key:
        sips = savedSips(dates) + ([current_sip] if current_sip else [])
        water_sessions_cache['key'] = key
        water_sessions_cache['sessions'] = sessionRows(sessions, sips)
    unsent_ids = water.unsentIds()
    return {'open': water.readSession() != None, 'sessions': water_sessions_cache['sessions'], 'unsent': len(unsent_ids),
            'unsent_ids': unsent_ids, 'send_error': water_status['send_error']}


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
                 'timeout_sent_at': None, 'keep_alive_paused': False, 'error': '', 'history': [], 'live_values': [], 'messages': [], 'frames': [], 'sent': []}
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
    state['water'] = readWater(state['history'])
    state['battery'] = readBattery()
    return state


def requestDate(handler):
    # The request's ?date=YYYY-MM-DD, today when there is none, or None when it isn't a real date.
    query = urllib.parse.parse_qs(handler.path.partition('?')[2])
    date = query.get('date', [localDate(time.time())])[0]
    try:
        time.strptime(date, '%Y-%m-%d')
    except ValueError:
        return None
    return date if len(date) == 10 else None


def getRequest(handler):
    path = handler.path.split('?', 1)[0]
    if path == '/api/status':
        return sendJson(handler, 200, readState())
    if path in ('/api/holds', '/api/water-sessions'):
        date = requestDate(handler)
        if date == None:
            return sendJson(handler, 400, {'error': 'Use ?date=YYYY-MM-DD.'})
    if path == '/api/water-sessions':
        return sendJson(handler, 200, {'sessions': waterSessionsOn(date)})
    if path == '/api/holds':
        # One day's finished kitchen scale holds, as the logger saved them.
        holds_path = f'{arboreader.holds_dir}/holds-{date}.csv'
        text = ','.join(arboreader.HOLD_COLUMNS) + '\n'
        if os.access(holds_path, os.F_OK):
            handle = open(holds_path)
            text = handle.read()
            handle.close()
        return sendResponse(handler, 200, text.encode(), 'text/csv; charset=utf-8')
    if path == '/api/containers':
        return sendJson(handler, 200, {'containers': containers.inventory()})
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
    limit = 1024 if handler.path == '/api/desk-water' else 256
    if length == None or not length.isdecimal() or int(length) > limit:
        return sendJson(handler, 400, {'error': f'Water body must be at most {limit} bytes.'})
    try:
        body = json.loads(handler.rfile.read(int(length)))
    except ValueError:
        body = None
    if handler.path == '/api/desk-water':
        handler.desk_water_status_poll = isinstance(body, dict) and body.get('action') == 'status' and body.get('recording_only') == True
        code, reply = desk_water.applyWaterControl(body, readState)
        return sendJson(handler, code, reply)
    if not isinstance(body, dict) or body.get('action') not in ('start', 'end'):
        return sendJson(handler, 400, {'error': 'Body must be {"action": "start" or "end"}.'})
    desk_water.pending_weight = None
    if body['action'] == 'start':
        water.startSession()
    else:
        water.endSession()
    return sendJson(handler, 202, readWater())


def postContainers(handler):
    length = handler.headers.get('Content-Length')
    if length == None or not length.isdecimal() or int(length) > 1024:
        return sendJson(handler, 400, {'error': 'Container body must be at most 1024 bytes.'})
    try:
        body = json.loads(handler.rfile.read(int(length)))
    except ValueError:
        body = None
    code, reply = containers.applyContainerControl(body, readState)
    return sendJson(handler, code, reply)


def postRequest(handler):
    # A custom header keeps cross-origin forms from changing the scale connection.
    if handler.headers.get('X-Arboleaf-Control') != 'dashboard':
        return sendJson(handler, 403, {'error': 'Dashboard control header required.'})
    if handler.path == '/api/timeout':
        return postTimeout(handler)
    if handler.path == '/api/context':
        return postContext(handler)
    if handler.path == '/api/unplugged':
        # The charger was just unplugged: the battery estimate starts again from 100%.
        arboreader.writeJson(battery_path, {'unplugged_at': time.time()})
        return sendJson(handler, 202, readBattery())
    if handler.path in ('/api/water', '/api/desk-water'):
        return postWater(handler)
    if handler.path == '/api/containers':
        return postContainers(handler)
    actions = {'/api/connect': True, '/api/disconnect': False}
    if handler.path not in actions:
        return sendJson(handler, 404, {'error': 'Not found.'})
    connect = actions[handler.path]
    arboreader.writeControl(connect)
    return sendJson(handler, 202, {'connect': connect})


def logRequest(handler, code='-', size='-'):
    if handler.path in ('/api/status', '/api/cs10e', '/api/holds') and code == 200:
        return
    if handler.path == '/api/desk-water' and code == 200 and getattr(handler, 'desk_water_status_poll', False):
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
