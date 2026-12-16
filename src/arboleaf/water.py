import csv
import datetime
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Desk water sessions: with a cup on the kitchen scale, each lift-and-set-back that leaves the cup
# lighter is a sip of (grams =) mL. The dashboard starts and ends sessions, which only decide when
# lifts count; the logger records sips; the dashboard sends them to the protein site:
#
#   POST /api/water-intake?source=Desk%20water
#   Content-Type: text/csv
#   id,timestamp,water_ml
#   sip-3f9c0a1b2c4d5e6f,2026-12-16T10:24:06-06:00,18.5
#
# The site answers 2xx with a CSV receipt (added, duplicates). Unsent sips are retried with the
# same ids, which the site counts as duplicates. A sip's timestamp is when the cup was lifted.

SOURCE = 'Desk water'
INTAKE_URL = os.environ.get('ARBOLEAF_WATER_URL', 'http://127.0.0.1:8010/api/water-intake')
state_dir = os.path.expanduser(os.environ.get('ARBOLEAF_STATE_DIR', '~/.local/state/norcalisthenics-arboleaf'))
# Every desk session (session_id, started_at, ended_at; ISO times), oldest first. The open session
# is the last row, with ended_at blank. Its sips are the holds marked with one between those times.
sessions_path = f'{state_dir}/water-sessions.csv'
SESSION_COLUMNS = ['session_id', 'started_at', 'ended_at', 'tag', 'anchor_g', 'manual_ml']
# Sips waiting to be sent (id, timestamp, water_ml; no header). The sender moves them to
# sending_path before posting, renaming the outbox first so new sips land in a fresh one.
outbox_path = f'{state_dir}/water-outbox.csv'
sending_path = f'{state_dir}/water-sending.csv'
# Confirmed return sips are stored with the session, then moved into the existing delivery queue.
manual_cursor_path = f'{state_dir}/water-manual-cursor.json'

# Only weight changes count, never the zero, so the tare doesn't matter (cup on or off, or drifted).
# A frame LIFT_G below the last settled weight means the cup came off; the lowest frame while it is
# off is the empty scale, and a settled weight LIFT_G above that is the cup back on.
LIFT_G = 30.0
# A weight counts once it has held SETTLE_SECONDS; smaller drops than MIN_SIP_G are noise and drift.
SETTLE_SECONDS = 3.0
MIN_SIP_G = 2.0
SAVED_WEIGHT_COUNT = 3
# Rows per request, well under the site's 64 KiB limit.
BATCH_ROWS = 500


def isoTime(seconds, timespec='seconds'):
    return datetime.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec=timespec)


def readRows(path):
    if not os.access(path, os.F_OK):
        return []
    handle = open(path, newline='')
    rows = [row for row in csv.reader(handle) if row]
    handle.close()
    return rows


def appendRow(path, row, header=None):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    new_file = not os.access(path, os.F_OK)
    handle = open(path, 'a', newline='')
    writer = csv.writer(handle, lineterminator='\n')
    if new_file and header:
        writer.writerow(header)
    writer.writerow(row)
    handle.close()


def parseIsoTime(text):
    return datetime.datetime.fromisoformat(text).timestamp() if text else None


def readWaterJson(path, default):
    if not os.access(path, os.F_OK):
        return default
    handle = open(path, encoding='utf-8')
    value = json.load(handle)
    handle.close()
    return value


def writeWaterJson(path, value):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    handle = open(path + '.tmp', 'w', encoding='utf-8')
    json.dump(value, handle)
    handle.close()
    os.replace(path + '.tmp', path)


def readSessions():
    sessions = []
    for row in readRows(sessions_path)[1:]:
        session = {'session_id': row[0], 'started_at': parseIsoTime(row[1]), 'ended_at': parseIsoTime(row[2]),
                   'tag': '', 'anchor_g': None, 'manual_ml': None}
        if len(row) == len(SESSION_COLUMNS) and row[3]:
            session['tag'] = row[3]
            session['anchor_g'] = float(row[4])
            session['manual_ml'] = float(row[5]) if row[5] else None
        sessions.append(session)
    return sessions


def readSession():
    sessions = readSessions()
    if not sessions or sessions[-1]['ended_at'] != None:
        return None
    return sessions[-1]


def writeSessions(sessions):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    handle = open(sessions_path + '.tmp', 'w', newline='')
    writer = csv.writer(handle, lineterminator='\n')
    writer.writerow(SESSION_COLUMNS)
    for session in sessions:
        ended_at = isoTime(session['ended_at'], 'milliseconds') if session['ended_at'] != None else ''
        writer.writerow([session['session_id'], isoTime(session['started_at'], 'milliseconds'), ended_at,
                         session['tag'], session['anchor_g'], session['manual_ml']])
    handle.close()
    os.replace(sessions_path + '.tmp', sessions_path)


def endSession(now=None):
    sessions = readSessions()
    if not sessions or sessions[-1]['ended_at'] != None:
        return sessions
    sessions[-1]['ended_at'] = now or time.time()
    writeSessions(sessions)
    return sessions


def startSession(tag='', anchor_g=None, manual_ml=None):
    now = time.time()
    sessions = readSessions()
    if sessions and sessions[-1]['ended_at'] == None:
        sessions[-1]['ended_at'] = now
    stamp = datetime.datetime.fromtimestamp(now).strftime('%Y%m%dT%H%M%S')
    sessions.append({'session_id': f'desk-{stamp}-{uuid.uuid4().hex[:6]}', 'started_at': now, 'ended_at': None,
                     'tag': tag, 'anchor_g': anchor_g, 'manual_ml': manual_ml})
    writeSessions(sessions)


def manualSipId(session):
    return 'sip-' + session['session_id']


def recentWeights(records):
    recent = []
    for record in sorted(records, key=lambda weight: weight['at'], reverse=True):
        if any(round(abs(record['grams'] - saved['grams']), 1) < MIN_SIP_G for saved in recent):
            continue
        recent.append(record)
        if len(recent) == SAVED_WEIGHT_COUNT:
            break
    return recent


def tagWeights(tag):
    return readWaterJson(f'{state_dir}/water-weights-{tag}.json', [])


def knownWeights(tag, sessions):
    records = tagWeights(tag)
    for session in reversed(sessions):
        if session['tag'] != tag:
            continue
        sip_id = manualSipId(session) if session['manual_ml'] else ''
        records.append({'id': session['session_id'], 'grams': session['anchor_g'], 'at': session['started_at'],
                        'sip_id': sip_id, 'water_ml': session['manual_ml']})
    return recentWeights(records)


def rememberWeight(session, grams, now, sip_id='', water_ml=None):
    tag = session['tag']
    if not tag:
        return
    record = {'id': uuid.uuid4().hex, 'grams': round(grams, 1), 'at': now, 'sip_id': sip_id, 'water_ml': water_ml}
    writeWaterJson(f'{state_dir}/water-weights-{tag}.json', recentWeights([record] + tagWeights(tag)))


def holdSettled(hold):
    return hold['end'] - hold['start'] >= SETTLE_SECONDS


# A lifted cup is remembered through scale power-offs and logger restarts, however long it is away:
# lifted_path holds the weight it left at and the empty scale's settled reading. A power cycle may
# zero the scale again, so after any reconnect the first settled reading must match that empty
# reading within REZERO_G before the old weight is trusted; otherwise tracking starts over.
lifted_path = f'{state_dir}/water-lifted.csv'
LIFTED_COLUMNS = ['lifted_at', 'before_g', 'before_sd_g', 'empty_g', 'empty_settled_g', 'session_id']
REZERO_G = 2.0


def newTracker():
    # before: the last settled hold; lifted_at: when the cup left the scale; empty_g: the lowest
    # frame since; empty_settled: the empty scale's settled reading; check_zero: waiting for the
    # first settled reading after a reconnect.
    session = readSession()
    tracker = {'before': None, 'lifted_at': None, 'empty_g': None, 'empty_settled': None, 'check_zero': False,
               'session_id': session['session_id'] if session else None}
    rows = readRows(lifted_path)
    if len(rows) != 2:
        return tracker
    lifted = dict(zip(rows[0], rows[1]))
    if session == None or lifted.get('session_id', session['session_id']) != session['session_id'] or float(lifted['lifted_at']) < session['started_at']:
        forgetLifted(tracker)
        return tracker
    tracker['before'] = {'mean': float(lifted['before_g']), 'sd': float(lifted['before_sd_g'])}
    tracker['lifted_at'] = float(lifted['lifted_at'])
    tracker['empty_g'] = float(lifted['empty_g'])
    tracker['empty_settled'] = float(lifted['empty_settled_g']) if lifted['empty_settled_g'] else None
    tracker['check_zero'] = True
    return tracker


def saveLifted(tracker):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    handle = open(lifted_path + '.tmp', 'w', newline='')
    empty_settled = '' if tracker['empty_settled'] == None else f'{tracker["empty_settled"]:.2f}'
    csv.writer(handle, lineterminator='\n').writerows([LIFTED_COLUMNS, [
        f'{tracker["lifted_at"]:.3f}', f'{tracker["before"]["mean"]:.2f}', f'{tracker["before"]["sd"]:.2f}',
        f'{tracker["empty_g"]:.2f}', empty_settled, tracker['session_id']]])
    handle.close()
    os.replace(lifted_path + '.tmp', lifted_path)


def forgetLifted(tracker):
    tracker['lifted_at'] = None
    tracker['empty_settled'] = None
    tracker['check_zero'] = False
    if os.access(lifted_path, os.F_OK):
        os.remove(lifted_path)


def connectionStarted(tracker):
    # A cup left on the scale is simply weighed again; a lifted one is checked against the zero.
    if tracker['lifted_at'] == None:
        tracker['before'] = None
    else:
        tracker['check_zero'] = True


def trackSips(tracker, grams, hold, now):
    # grams is every gram frame, stable or not; hold is the stable hold it joined, or None.
    session = readSession()
    if session == None:
        tracker['before'] = None
        tracker['session_id'] = None
        if tracker['lifted_at'] != None:
            forgetLifted(tracker)
        return
    if tracker['session_id'] != session['session_id']:
        forgetLifted(tracker)
        tracker['session_id'] = session['session_id']
        anchor_g = session['anchor_g']
        tracker['before'] = {'mean': anchor_g, 'sd': 0.0} if anchor_g != None else None
    if tracker['lifted_at'] == None:
        if tracker['before'] != None and grams < tracker['before']['mean'] - LIFT_G:
            tracker['lifted_at'] = now
            tracker['empty_g'] = grams
            saveLifted(tracker)
            return
        if hold != None and holdSettled(hold):
            tracker['before'] = dict(hold)
        return
    if tracker['check_zero']:
        if hold == None or not holdSettled(hold):
            return
        if tracker['empty_settled'] == None or abs(hold['mean'] - tracker['empty_settled']) > REZERO_G:
            print(f'lost track of the lifted cup across a reconnect: expected the empty scale at {tracker["empty_settled"]} g, read {hold["mean"]:.2f} g', flush=True)
            forgetLifted(tracker)
            tracker['before'] = dict(hold)
            return
        tracker['check_zero'] = False
    # Lifted: wait for the cup to settle back on the scale. A settled empty scale means it is still off.
    tracker['empty_g'] = min(tracker['empty_g'], grams)
    if hold == None or not holdSettled(hold) or hold['start'] < tracker['lifted_at']:
        return
    if hold['mean'] < tracker['empty_g'] + LIFT_G:
        if tracker['empty_settled'] == None or abs(hold['mean'] - tracker['empty_settled']) > 0.5:
            tracker['empty_settled'] = hold['mean']
            saveLifted(tracker)
        return
    before = tracker['before']
    drop = before['mean'] - hold['mean']
    if drop >= MIN_SIP_G:
        # The hold the cup came back to carries its sip; the logger saves it with the hold.
        hold['sip_ml'] = round(drop, 1)
        hold['sip_id'] = 'sip-' + uuid.uuid4().hex[:16]
        appendRow(outbox_path, [hold['sip_id'], isoTime(tracker['lifted_at']), hold['sip_ml']])
        rememberWeight(session, hold['mean'], now, hold['sip_id'], hold['sip_ml'])
        print(f'sip {drop:.1f} mL ({before["mean"]:.2f} -> {hold["mean"]:.2f} g)', flush=True)
    elif drop <= -MIN_SIP_G:
        rememberWeight(session, hold['mean'], now)
        print(f'cup refilled or swapped: {before["mean"]:.2f} -> {hold["mean"]:.2f} g', flush=True)
    tracker['before'] = dict(hold)
    forgetLifted(tracker)


def sendOutbox():
    # Returns '' once everything is sent, else the error. A failed batch stays in sending_path and
    # goes out again, with whatever arrived since, on the next call.
    # A .taking file left by a crash is drained first; a crash mid-drain only resends duplicates.
    taking_path = outbox_path + '.taking'
    for step in range(2):
        if os.access(taking_path, os.F_OK):
            for row in readRows(taking_path):
                appendRow(sending_path, row)
            os.remove(taking_path)
        if step == 0 and os.access(outbox_path, os.F_OK):
            os.replace(outbox_path, taking_path)
    sessions = readSessions()
    cursor = readWaterJson(manual_cursor_path, 0)
    if cursor < len(sessions):
        for session in sessions[cursor:]:
            if session['manual_ml']:
                appendRow(sending_path, [manualSipId(session), isoTime(session['started_at']), session['manual_ml']])
        # If interrupted before updating the cursor, the server deduplicates the repeated sip IDs.
        writeWaterJson(manual_cursor_path, len(sessions))
    pending = readRows(sending_path)
    if not pending:
        return ''
    # The site takes up to 64 KiB per request; a long outage's backlog goes out in batches.
    rows = pending[:BATCH_ROWS]
    body = io.StringIO()
    csv.writer(body, lineterminator='\n').writerows([['id', 'timestamp', 'water_ml']] + rows)
    url = INTAKE_URL + '?' + urllib.parse.urlencode({'source': SOURCE}, quote_via=urllib.parse.quote)
    request = urllib.request.Request(url, data=body.getvalue().encode(), headers={'Content-Type': 'text/csv'}, method='POST')
    try:
        response = urllib.request.urlopen(request, timeout=10)
        receipt = response.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as error:
        return f'{len(rows)} unsent: site answered HTTP {error.code}'
    except urllib.error.URLError as error:
        return f'{len(rows)} unsent: {error.reason}'
    except OSError as error:
        return f'{len(rows)} unsent: {error}'
    # The receipt should account for every sip; if it doesn't, keep them and send them again.
    counts = list(csv.DictReader(io.StringIO(receipt)))
    if counts and {'added', 'duplicates'} <= counts[0].keys():
        accounted = sum(int(row['added'] or 0) + int(row['duplicates'] or 0) for row in counts)
        if accounted != len(rows):
            return f'{len(rows)} unsent: receipt counts {accounted}'
    print(f'water: sent {len(rows)} sips; receipt ' + ' '.join(receipt.split()), flush=True)
    os.remove(sending_path)
    for row in pending[BATCH_ROWS:]:
        appendRow(sending_path, row)
    return ''


def unsentIds():
    return [row[0] for row in readRows(outbox_path) + readRows(sending_path)]
