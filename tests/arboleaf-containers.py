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

    # A brief lift still counts: the empty scale held only 2 s before the container went back.
    now += 60
    scale['history'] = [hold(now - 40, now - 30, 0.0), hold(now - 28, now - 20, 300.0), hold(now - 13, now - 11, -0.3),
                        hold(now - 6, now, 540.2)]
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    reply = control('tap')
    assert reply['mode'] == 'recorded' and reply['message'] == '', reply
    second = find(reply)['readings'][0]
    assert second['gross_g'] == 540.5

    # Scooping with the container left on the scale continues from its last reading.
    scale['history'].append(hold(now + 1, now + 20, 520.0))
    now += 20
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    reply = control('tap')
    scooped = find(reply)['readings'][0]
    assert reply['mode'] == 'recorded' and scooped['gross_g'] == 520.3, scooped
    control('void', reading_id=scooped['id'])

    # A tap before the weight settles asks the site to try again.
    scale['history'].append(hold(now + 1, now + 2, 0.0))
    scale['history'].append(hold(now + 3, now + 4, 515.0))
    now += 4
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    assert control('tap')['mode'] == 'settling'
    now += 60
    settleScale(0.2, 540.2)
    reply = control('tap')
    assert reply['mode'] == 'recorded' and reply['message'] == ''
    second = find(reply)['readings'][0]
    assert second['gross_g'] == 540.0

    # Voiding keeps the row; the container shows the reading before it.
    reply = control('void', reading_id=second['id'])
    remaining = find(reply)['readings']
    assert second['id'] not in [reading['id'] for reading in remaining] and remaining[0]['gross_g'] == 540.5
    status, reply = containers.applyContainerControl({'action': 'void', 'tag': TAG, 'reading_id': second['id']}, readScale)
    assert status == 400

    reply = control('update', empty_g=212.4)
    assert find(reply)['readings'][0]['net_g'] == 328.1
    assert find(reply)['note'] == ''
    reply = control('update', note='IKEA jar')
    assert find(reply)['note'] == 'IKEA jar' and find(reply)['empty_g'] == 212.4
    # The Inventory's note box replaces the note, and a blank one clears it.
    reply = control('update', note='Shelf bin')
    assert find(reply)['note'] == 'Shelf bin' and reply['message'] == 'Note saved.'
    assert find(control('update', note=''))['note'] == '' and find(reply)['empty_g'] == 212.4
    code, reply = containers.applyContainerControl({'action': 'update', 'tag': TAG, 'note': 'x'*65}, readScale)
    assert code == 400
    control('update', note='IKEA jar')

    # Filling on the scale: the last reading's hold is lighter, but it is the container, not the empty scale.
    fill_tag = '04:f1:11'
    settleScale(0.0, 348.1)
    control('pair', tag=fill_tag, item_key='water1')
    scale['history'].append(hold(now + 1, now + 9, 353.5))
    scale['live_values'] = [{'time': now + 9, 'unit': 'g', 'flags': 8}]
    reply = control('tap', tag=fill_tag)
    readings = find(reply, fill_tag)['readings']
    assert readings[0]['gross_g'] == 353.5 and readings[0]['base_g'] == 0.0, readings
    # Put down unscanned, then filled: the container's own hold weighs what it last did.
    scale['history'] = [hold(now + 20, now + 25, 0.0), hold(now + 30, now + 35, 353.0), hold(now + 40, now + 49, 380.0)]
    scale['live_values'] = [{'time': now + 49, 'unit': 'g', 'flags': 8}]
    reply = control('tap', tag=fill_tag)
    assert find(reply, fill_tag)['readings'][0]['gross_g'] == 380.5, find(reply, fill_tag)['readings']

    # A weight that arrived over 30 s ago, drifting by 0.5 g at most, only opens the item.
    stale_tag = '04:57:01'
    settleScale(0.0, 400.0)
    control('pair', tag=stale_tag, item_key='oats1', empty_g=150.0)
    now += 100
    scale['history'] = [hold(now - 90, now - 80, 0.0), hold(now - 70, now - 40, 612.0), hold(now - 39, now - 20, 612.5),
                        hold(now - 19, now, 612.1)]
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    reply = control('tap', tag=stale_tag)
    assert reply['mode'] == 'unchanged' and len(find(reply, stale_tag)['readings']) == 1, reply
    reply = control('tap', tag=stale_tag, force=True)
    assert reply['mode'] == 'recorded' and find(reply, stale_tag)['readings'][0]['gross_g'] == 612.1
    # A change over 0.5 g is a new weight.
    scale['history'].append(hold(now + 1, now + 9, 590.0))
    now += 9
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    assert control('tap', tag=stale_tag)['mode'] == 'recorded'
    # Lighter than the empty container is something else on the scale.
    now += 60
    settleScale(0.0, 90.0)
    reply = control('tap', tag=stale_tag)
    assert reply['mode'] == 'too_light' and len(find(reply, stale_tag)['readings']) == 3, reply

    # Desk-water tags stay with desk water.
    water.writeWaterJson(f'{water.state_dir}/water-containers.json', {'04:dd:01': 'Desk glass'})
    assert control('tap', tag='04:dd:01') == {'tag': '04:dd:01', 'desk_water': True}

    kinds = [row['kind'] for row in containers.readLedger() if row['tag'] == TAG]
    assert kinds == ['pair', 'reading', 'reading', 'reading', 'void', 'reading', 'void', 'update', 'note', 'note', 'note', 'note'], kinds

    # The dashboard history lists every reading newest first; changes skip voided readings.
    history = containers.containerHistory(containers.readContainers()[TAG])
    readings = history['readings']
    assert history['name'] == history['item_key'] and history['note'] == 'IKEA jar'
    assert len(readings) == 4 and [reading['at'] for reading in readings] == sorted([reading['at'] for reading in readings], reverse=True)
    kept = [reading for reading in readings if not reading['voided']]
    assert len(kept) == 2 and kept[-1]['change_g'] == None
    assert kept[0]['change_g'] == round(kept[0]['gross_g'] - kept[1]['gross_g'], 1)
    assert all(reading['change_g'] == None for reading in readings if reading['voided'])
    assert all(reading['net_g'] == round(reading['gross_g'] - 212.4, 1) for reading in readings)

    # The site's requests carry the item's name; only a request about the container's own item records it.
    item_key = history['item_key']
    control('lookup', item_key='other-item', name='Rice')
    assert containers.readContainers()[TAG]['name'] == ''
    control('lookup', item_key=item_key, name='Oats')
    control('lookup', item_key=item_key, name='Oats')
    assert containers.containerHistory(containers.readContainers()[TAG])['name'] == 'Oats'
    reply = control('lookup', item_key=item_key, name='Rolled oats')
    assert find(reply)['name'] == 'Rolled oats'
    assert [row['name'] for row in containers.readLedger() if row['kind'] == 'update' and row['name']] == ['Oats', 'Rolled oats']
    assert find(control('lookup', item_key=item_key, name='bad\tname'))['name'] == 'Rolled oats'

    # A ledger written before the name column gains it in its header; old rows read a blank name.
    old_columns = containers.LEDGER_COLUMNS[:-1]
    containers.ledger_path = fixture.name + '/old-ledger.csv'
    water.appendRow(containers.ledger_path, ['id1', '2026-12-18T18:00:12-06:00', 'pair', '04:ee', 'oats1', 'jar', '', '', '', '', '', ''], old_columns)
    assert containers.readContainers()['04:ee']['name'] == ''
    control('lookup', tag='04:ee', item_key='oats1', name='Oats')
    handle = open(containers.ledger_path)
    assert handle.readline().strip() == ','.join(containers.LEDGER_COLUMNS)
    handle.close()
    assert containers.readContainers()['04:ee']['name'] == 'Oats' and containers.readContainers()['04:ee']['note'] == 'jar'
    print('PASS: container pairing, tare-independent readings, repeat taps, voids, updates and history')


main()
