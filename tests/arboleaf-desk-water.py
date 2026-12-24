#!/usr/bin/env python3
"""Exercise desk-water tags against isolated session, weight, and delivery files."""

import csv
import io
import os
import sys
import tempfile
import time


fixture = tempfile.TemporaryDirectory()
os.environ['ARBOLEAF_STATE_DIR'] = fixture.name
sys.path.insert(0, 'src/arboleaf')
import desk_water
import water


now = time.time()
scale = {'connected': False}


def fakeTime():
    return now


def readScale():
    return scale


def hold(grams):
    return {'start': now - 3, 'end': now, 'mean': grams, 'sd': 0}


def settleScale(grams):
    scale.update({'connected': True, 'history': [hold(grams)],
                  'live_values': [{'time': now, 'unit': 'g', 'flags': 8}]})


def control(action, tag='04:a0:15:21', **fields):
    status, reply = desk_water.applyWaterControl({'action': action, 'tag': tag, **fields}, readScale)
    assert status == 200, reply
    return reply


def tap():
    desk_water.last_tap['at'] = -desk_water.TAP_INTERVAL
    return control('tap')


def drink(tracker, grams):
    global now
    now += 1
    water.trackSips(tracker, 0, None, now)
    now += 4
    water.trackSips(tracker, grams, hold(grams), now)


def main():
    global now
    time.time = fakeTime
    water.appendRow(water.sessions_path, ['old', water.isoTime(now - 200), water.isoTime(now - 100)],
                    ['session_id', 'started_at', 'ended_at'])
    assert water.readSessions()[0]['tag'] == ''
    assert tap()['mode'] == 'unpaired'
    assert control('register', name='Desk glass')['mode'] == 'waiting'
    settleScale(420)
    reply = control('check')
    assert reply['mode'] == 'choose' and not reply['weights']
    assert control('anchor', measurement=reply['measurement']['id'])['recording']
    assert control('status', recording_only=True) == {
        'recording': True, 'active_tag': '04:a0:15:21', 'latest_g': 420, 'empty_g': None, 'full_ml': None}
    tracker = water.newTracker()
    water.trackSips(tracker, 420, hold(420), now)
    drink(tracker, 400)
    drink(tracker, 390)
    drink(tracker, 380)
    reply = tap()
    assert not reply['recording']
    assert control('status', recording_only=True) == {
        'recording': False, 'active_tag': '', 'latest_g': 380, 'empty_g': None, 'full_ml': None}
    weights = reply['weights']
    assert [weight['grams'] for weight in weights] == [380, 390, 400]
    assert all(weight['sip_id'] for weight in weights)
    assert control('tap')['ignored']

    # Bottle settings draw the level; blank clears, bad values are refused.
    reply = control('bottle', empty_g=300, full_ml=500)
    assert reply['empty_g'] == 300 and reply['full_ml'] == 500
    assert reply['bottles'] == [{'tag': reply['tag'], 'name': 'Desk glass', 'empty_g': 300, 'full_ml': 500,
                                 'latest_g': 380, 'latest_at': reply['weights'][0]['at']}]
    assert control('status', recording_only=True)['full_ml'] == 500
    assert water.readWaterJson(desk_water.bottles_path, {})
    assert control('bottle', empty_g='', full_ml=None)['full_ml'] == None
    # Saving with a name renames the bottle; a blank name is refused.
    assert control('bottle', name='Desk flask', empty_g=300, full_ml=500)['bottles'][0]['name'] == 'Desk flask'
    code, reply = desk_water.applyWaterControl({'action':'bottle', 'tag':reply['tag'], 'name':' '}, lambda: {})
    assert code == 400
    for bad in ({'empty_g': -1}, {'full_ml': 0}, {'empty_g': True}, {'full_ml': '500'}):
        code, reply = desk_water.applyWaterControl(dict(bad, action='bottle', tag='04:a0:15:21'), lambda: {})
        assert code == 400, bad

    now += 5
    settleScale(370)
    reply = tap()
    assert reply['mode'] == 'choose' and not reply['recording']
    token = reply['measurement']['id']
    now += 5
    settleScale(368)
    reply = control('log', measurement=token, reference=weights[2]['id'])
    assert reply['mode'] == 'choose' and not reply['recording']
    token = reply['measurement']['id']
    reply = control('log', measurement=token, reference=weights[2]['id'])
    assert reply['recording'] and '32 mL queued' in reply['message']
    assert control('log', measurement=token, reference=weights[2]['id'])['recording']
    session = water.readSession()
    assert session['manual_ml'] == 32
    assert len([row for row in water.readSessions() if row['manual_ml']]) == 1

    # A lift from the ended session cannot be compared with the next session.
    now += 1
    water.trackSips(tracker, 368, hold(368), now)
    now += 1
    water.trackSips(tracker, 0, None, now)
    assert tracker['lifted_at'] != None
    assert not tap()['recording']
    now += 5
    settleScale(368.5)
    assert tap()['recording']
    assert water.newTracker()['lifted_at'] == None
    water.trackSips(tracker, 368.5, hold(368.5), now)
    assert tracker['lifted_at'] == None

    # Explicit controls share the NFC session without toggling it on a retry.
    water.writeWaterJson(desk_water.containers_path, {'04:a0:15:21': 'Desk flask', '04:bb': 'Spare bottle'})
    active_id = water.readSession()['session_id']
    assert control('stop', tag='04:bb')['active_tag'] == '04:a0:15:21'
    assert control('start', tag='04:bb')['active_tag'] == '04:a0:15:21'
    assert water.readSession()['session_id'] == active_id
    assert not control('stop')['recording']
    assert not control('stop')['recording']
    assert control('start')['recording']
    active_id = water.readSession()['session_id']
    assert control('start')['recording']
    assert water.readSession()['session_id'] == active_id
    assert not tap()['recording']

    delivered = []

    def deliver(request, timeout):
        assert request.full_url.endswith('?source=Desk%20water')
        rows = list(csv.DictReader(io.StringIO(request.data.decode())))
        delivered.extend(rows)
        return io.BytesIO(f'added,duplicates\n{len(rows)},0\n'.encode())

    water.urllib.request.urlopen = deliver
    assert water.sendOutbox() == ''
    assert water.sendOutbox() == ''
    assert len(delivered) == 4
    assert [row['water_ml'] for row in delivered if row['id'] == water.manualSipId(session)] == ['32.0']
    water.startSession('04:bb', 232)
    water.startSession('04:bb', 190)
    assert water.knownWeights('04:bb', water.readSessions())[0]['grams'] == 190
    settleScale(0)
    assert desk_water.settledWeight(scale)['grams'] == 0
    print('PASS: tag setup, three weights, duplicate taps, stale preview and lift, confirmed sip delivery')


if __name__ == '__main__':
    main()
