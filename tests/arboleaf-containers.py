#!/usr/bin/env python3
"""Exercise tagged pantry containers against an isolated ledger. Run from the repo root."""

import os
import sys
import tempfile
import time


fixture = tempfile.TemporaryDirectory()
os.environ['ARBOLEAF_STATE_DIR'] = fixture.name
sys.path.insert(0, 'src/arboleaf')
import containers
import water


now = time.time()
scale = {'connected': False}
TAG = '04:c1:22:9a'


def fakeTime():
    return now


def readScale():
    return scale


def hold(start, end, grams):
    return {'start': start, 'end': end, 'mean': grams, 'sd': 0}


def settleScale(*weights):
    # Settled holds 10 s apart, the last one still current.
    history = []
    start = now - 10*len(weights)
    for grams in weights:
        history.append(hold(start, start + 5, grams))
        start += 10
    history[-1]['end'] = now
    scale.update({'connected': True, 'history': history, 'live_values': [{'time': now, 'unit': 'g', 'flags': 8}]})


def control(action, tag=TAG, **fields):
    status, reply = containers.applyContainerControl({'action': action, 'tag': tag, **fields}, readScale)
    assert status == 200, reply
    return reply


def find(reply, tag=TAG):
    for container in reply['containers']:
        if container['tag'] == tag:
            return container
    return None


def main():
    global now
    time.time = fakeTime
    assert control('tap')['mode'] == 'unpaired'
    assert control('lookup')['mode'] == 'unpaired'
    assert containers.applyContainerControl({'action': 'list'}, readScale) == (200, {'containers': []})

    # Pairing with nothing settled records no reading.
    reply = control('pair', item_key='mvq1abc', empty_g=None)
    assert reply['mode'] == 'waiting' and find(reply)['readings'] == []
    status, reply = containers.applyContainerControl({'action': 'pair', 'tag': TAG, 'item_key': 'mvq1abc', 'note': 'Again'}, readScale)
    assert status == 400

    # A re-tared scale reads below zero when empty; the rise is still the container's weight.
    settleScale(-150.0, 612.4)
    reply = control('tap')
    assert reply['mode'] == 'recorded' and 'void' in reply['message']
    first = find(reply)['readings'][0]
    assert first['gross_g'] == 762.4 and first['base_g'] == -150.0 and first['net_g'] == None
    assert control('tap')['reading_id'] == first['id']
    assert control('lookup')['mode'] == 'paired'
    assert len(find(control('tap'))['readings']) == 1

    # The scale emptied too quickly to settle: the old hold is not trusted as the base.
    now += 60
    scale['history'] = [hold(now - 40, now - 30, 0.0), hold(now - 28, now - 20, 300.0), hold(now - 13, now - 12, -0.3),
                        hold(now - 6, now, 520.0)]
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    assert control('tap')['mode'] == 'waiting'
    now += 60
    settleScale(0.2, 540.2)
    reply = control('tap')
    assert reply['mode'] == 'recorded' and reply['message'] == ''
    second = find(reply)['readings'][0]
    assert second['gross_g'] == 540.0

    # Voiding keeps the row; the container shows the reading before it.
    reply = control('void', reading_id=second['id'])
    assert [reading['id'] for reading in find(reply)['readings']] == [first['id']]
    status, reply = containers.applyContainerControl({'action': 'void', 'tag': TAG, 'reading_id': second['id']}, readScale)
    assert status == 400

    reply = control('update', empty_g=212.4)
    assert find(reply)['readings'][0]['net_g'] == 550.0
    assert find(reply)['note'] == ''
    reply = control('update', note='IKEA jar')
    assert find(reply)['note'] == 'IKEA jar' and find(reply)['empty_g'] == 212.4

    # Desk-water tags stay with desk water.
    water.writeWaterJson(f'{water.state_dir}/water-containers.json', {'04:dd:01': 'Desk glass'})
    assert control('tap', tag='04:dd:01') == {'tag': '04:dd:01', 'desk_water': True}

    kinds = [row['kind'] for row in containers.readLedger()]
    assert kinds == ['pair', 'reading', 'reading', 'void', 'update', 'update'], kinds
    print('PASS: container pairing, tare-independent readings, repeat taps, voids and updates')


main()
