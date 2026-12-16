import csv
import datetime
import io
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
# The open session (session_id, started_at); no file means no session.
session_path = f'{state_dir}/water-session.csv'
# Sips waiting to be sent (id, timestamp, water_ml; no header). The sender moves them to
# sending_path before posting, renaming the outbox first so new sips land in a fresh one.
outbox_path = f'{state_dir}/water-outbox.csv'
sending_path = f'{state_dir}/water-sending.csv'
# Every session start, end and sip ever recorded, for the dashboard and for checking the site.
events_path = f'{state_dir}/water-events.csv'
EVENT_COLUMNS = ['event', 'id', 'session_id', 'timestamp', 'water_ml', 'before_g', 'after_g', 'before_sd_g', 'after_sd_g']

# Only weight changes count, never the zero, so the tare doesn't matter (cup on or off, or drifted).
# A frame LIFT_G below the last settled weight means the cup came off; the lowest frame while it is
# off is the empty scale, and a settled weight LIFT_G above that is the cup back on.
LIFT_G = 30.0
# A weight counts once it has held SETTLE_SECONDS; smaller drops than MIN_SIP_G are noise and drift.
SETTLE_SECONDS = 3.0
MIN_SIP_G = 2.0
# Rows per request, well under the site's 64 KiB limit.
BATCH_ROWS = 500


def isoTime(seconds):
    return datetime.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec='seconds')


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


def readSession():
    rows = readRows(session_path)
    if len(rows) < 2:
        return None
    return {'session_id': rows[1][0], 'started_at': float(rows[1][1])}


def recordEvent(event, session_id, seconds, sip=None):
    # sip: {'water_ml', 'before_g', 'after_g', 'before_sd_g', 'after_sd_g'}; only sips are sent.
    event_id = ('sip-' if sip else event + '-') + uuid.uuid4().hex[:16]
    timestamp = isoTime(seconds)
    sip = sip or {}
    appendRow(events_path, [event, event_id, session_id, timestamp] + [sip.get(column, '') for column in EVENT_COLUMNS[4:]], EVENT_COLUMNS)
    if event == 'sip':
        appendRow(outbox_path, [event_id, timestamp, sip['water_ml']])


def startSession():
    session = readSession()
    now = time.time()
    if session != None:
        recordEvent('session_end', session['session_id'], now)
    stamp = datetime.datetime.fromtimestamp(now).strftime('%Y%m%dT%H%M%S')
    session_id = f'desk-{stamp}-{uuid.uuid4().hex[:6]}'
    recordEvent('session_start', session_id, now)
    handle = open(session_path + '.tmp', 'w', newline='')
    csv.writer(handle, lineterminator='\n').writerows([['session_id', 'started_at'], [session_id, f'{now:.3f}']])
    handle.close()
    os.replace(session_path + '.tmp', session_path)


def endSession():
    session = readSession()
    if session == None:
        return
    recordEvent('session_end', session['session_id'], time.time())
    os.remove(session_path)


def holdSettled(hold):
    return hold['end'] - hold['start'] >= SETTLE_SECONDS


def trackSips(tracker, grams, hold, now):
    # tracker: {'before': the last settled hold, 'lifted_at': when the cup left the scale, 'empty_g':
    # the lowest frame since}. grams is every gram frame, stable or not; hold is the stable hold it
    # joined, or None.
    session = readSession()
    if session == None:
        tracker['before'] = None
        tracker['lifted_at'] = None
        return
    if tracker['lifted_at'] == None:
        if tracker['before'] != None and grams < tracker['before']['mean'] - LIFT_G:
            tracker['lifted_at'] = now
            tracker['empty_g'] = grams
            return
        if hold != None and holdSettled(hold):
            tracker['before'] = dict(hold)
        return
    # Lifted: wait for the cup to settle back on the scale. A settled empty scale means it is still off.
    tracker['empty_g'] = min(tracker['empty_g'], grams)
    if hold == None or not holdSettled(hold) or hold['start'] <= tracker['lifted_at'] or hold['mean'] < tracker['empty_g'] + LIFT_G:
        return
    before = tracker['before']
    drop = before['mean'] - hold['mean']
    if drop >= MIN_SIP_G:
        recordEvent('sip', session['session_id'], tracker['lifted_at'], {
            'water_ml': round(drop, 1), 'before_g': round(before['mean'], 2), 'after_g': round(hold['mean'], 2),
            'before_sd_g': round(before['sd'], 2), 'after_sd_g': round(hold['sd'], 2)})
        print(f'sip {drop:.1f} mL ({before["mean"]:.2f} -> {hold["mean"]:.2f} g)', flush=True)
    elif drop <= -MIN_SIP_G:
        print(f'cup refilled or swapped: {before["mean"]:.2f} -> {hold["mean"]:.2f} g', flush=True)
    tracker['before'] = dict(hold)
    tracker['lifted_at'] = None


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


def unsentCount():
    return len(readRows(outbox_path)) + len(readRows(sending_path))


def sessionSummary(session_id):
    rows = readRows(events_path)
    sips = [dict(zip(EVENT_COLUMNS, row)) for row in rows[1:] if row[0] == 'sip' and row[2] == session_id]
    total = sum(float(sip['water_ml']) for sip in sips)
    return {'count': len(sips), 'total_ml': round(total, 1), 'recent': [{'timestamp': sip['timestamp'], 'water_ml': float(sip['water_ml'])} for sip in sips[-10:]]}
