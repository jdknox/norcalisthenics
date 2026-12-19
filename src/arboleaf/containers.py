import csv
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid

import desk_water
import water

# Pantry containers with NFC tags. Every pairing, change and weighing is a row in ledger_path,
# which only grows: a wrong reading is voided by a later row that names it, never edited. The
# container list is rebuilt from the ledger, so the ledger alone holds the whole history.
#
#   pair     tag, item_key, note (which container, e.g. 'IKEA jar'), empty_g (blank when unknown)
#   update   tag and the fields that changed (blank fields keep their value)
#   reading  tag, item_key, scale_g, base_g, gross_g, hold_start
#   void     tag, ref_id (the voided reading)
#
# A reading weighs the container against the empty scale before it, or against its own last
# reading when it stayed on the scale. A tare, reset or power cycle shifts both holds alike, so
# the scale's zero doesn't matter.
ledger_path = f'{water.state_dir}/container-readings.csv'
LEDGER_COLUMNS = ['id', 'at', 'kind', 'tag', 'item_key', 'note', 'empty_g', 'scale_g', 'base_g', 'gross_g', 'hold_start', 'ref_id']
# The empty scale must be at least this much lighter than the container on it.
MIN_STEP_G = 5.0
# The hold before the container is expected at zero; further off, the reading is kept with a warning.
ZERO_G = water.REZERO_G
MAX_EMPTY_G = 20000.0
RECENT_READINGS = 5
# The protein site's saved state, read only for pantry item names.
ITEMS_URL = os.environ.get('ARBOLEAF_ITEMS_URL', 'http://127.0.0.1:8010/api/storage?key=protein-loadout%3Av1')


def readLedger():
    rows = water.readRows(ledger_path)
    return [dict(zip(rows[0], row)) for row in rows[1:]]


def appendLedger(row):
    row['id'] = uuid.uuid4().hex
    row['at'] = water.isoTime(time.time())
    water.appendRow(ledger_path, [row.get(column, '') for column in LEDGER_COLUMNS], LEDGER_COLUMNS)
    return row


def optionalGrams(text):
    return float(text) if text != '' else None


def readContainers():
    # Each tag's container as the ledger leaves it, with its readings oldest first.
    containers = {}
    readings = {}
    for row in readLedger():
        tag = row['tag']
        if row['kind'] == 'pair':
            containers[tag] = {'tag': tag, 'item_key': row['item_key'], 'note': row['note'],
                               'empty_g': optionalGrams(row['empty_g']), 'paired_at': row['at'], 'readings': []}
        elif row['kind'] == 'update':
            if row['note']:
                containers[tag]['note'] = row['note']
            if row['empty_g']:
                containers[tag]['empty_g'] = float(row['empty_g'])
        elif row['kind'] == 'reading':
            reading = {'id': row['id'], 'at': row['at'], 'item_key': row['item_key'], 'scale_g': float(row['scale_g']),
                       'base_g': float(row['base_g']), 'gross_g': float(row['gross_g']),
                       'hold_start': float(row['hold_start']), 'voided': False}
            containers[tag]['readings'].append(reading)
            readings[row['id']] = reading
        elif row['kind'] == 'void':
            readings[row['ref_id']]['voided'] = True
    return containers


def containerSummary(container):
    # The latest unvoided readings, newest first, each with its net weight when the empty weight is known.
    recent = []
    for reading in reversed(container['readings']):
        if reading['voided']:
            continue
        summary = dict(reading)
        summary['net_g'] = round(reading['gross_g'] - container['empty_g'], 1) if container['empty_g'] != None else None
        recent.append(summary)
        if len(recent) == RECENT_READINGS:
            break
    return {'tag': container['tag'], 'item_key': container['item_key'], 'note': container['note'],
            'empty_g': container['empty_g'], 'paired_at': container['paired_at'], 'readings': recent}


def containerList(containers):
    return [containerSummary(container) for container in containers.values()]


def itemNames():
    # Pantry item names by key; empty when the protein site doesn't answer, so keys show instead.
    try:
        response = urllib.request.urlopen(ITEMS_URL, timeout=2)
        reply = json.loads(response.read())
        response.close()
        state = json.loads(reply['value']) if reply['value'] else {}
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError):
        return {}
    names = {}
    for item in state.get('scoop_items', []):
        names[item['key']] = item['name']
    return names


def containerHistory(container, names):
    # Every reading newest first, voided ones flagged, each with its net weight when the empty
    # weight is known and its change from the previous unvoided reading.
    history = []
    previous = None
    for reading in container['readings']:
        entry = dict(reading)
        entry['net_g'] = round(reading['gross_g'] - container['empty_g'], 1) if container['empty_g'] != None else None
        entry['change_g'] = None
        if not reading['voided']:
            if previous != None:
                entry['change_g'] = round(reading['gross_g'] - previous['gross_g'], 1)
            previous = reading
        history.append(entry)
    history.reverse()
    return {'tag': container['tag'], 'item_key': container['item_key'],
            'name': names.get(container['item_key'], container['item_key']), 'note': container['note'],
            'empty_g': container['empty_g'], 'paired_at': container['paired_at'], 'readings': history}


def inventory():
    names = itemNames()
    return [containerHistory(container, names) for container in readContainers().values()]


def currentHold(state):
    # The hold the scale is on now, if its frames are live grams, and whether it has settled.
    if not state['connected'] or not state['history'] or not state['live_values']:
        return None, False
    current = state['history'][-1]
    frame = state['live_values'][-1]
    if frame['unit'] != 'g' or not frame['flags'] & 0x08 or current.get('closed'):
        return None, False
    if frame['time'] != current['end'] or time.time() - current['end'] > desk_water.LIVE_SECONDS:
        return None, False
    return current, water.holdSettled(current)


def latestReading(container):
    for reading in reversed(container['readings']):
        if not reading['voided']:
            return reading
    return None


def stepWeight(state, last_reading):
    # The container's weight from its settled hold, measured against either the empty scale
    # (the last hold at least MIN_STEP_G lighter) or the hold of its last reading when it never
    # left the scale since. Both are differences, so the scale's zero doesn't matter. Brief
    # holds count: every hold is made of frames the scale itself marked stable.
    current, settled = currentHold(state)
    if not current:
        return None, 'waiting', 'Put the container on the scale.'
    if not settled:
        return None, 'settling', 'Waiting for the weight to settle…'
    scale_g = round(current['mean'], 1)
    weight = {'scale_g': scale_g, 'hold_start': round(current['start'], 3)}
    for hold in reversed(state['history'][:-1]):
        if hold['mean'] <= current['mean'] - MIN_STEP_G:
            weight['base_g'] = round(hold['mean'], 1)
            weight['gross_g'] = round(current['mean'] - hold['mean'], 1)
            return weight, 'recorded', ''
        if last_reading and round(hold['start'], 3) == last_reading['hold_start']:
            weight['gross_g'] = round(last_reading['gross_g'] + current['mean'] - last_reading['scale_g'], 1)
            weight['base_g'] = round(scale_g - weight['gross_g'], 1)
            return weight, 'recorded', ''
    return None, 'waiting', 'Lift the container off the scale for a moment, put it back and scan again.'


def recordReading(containers, tag, scale_state):
    container = containers[tag]
    last_reading = latestReading(container)
    weight, mode, message = stepWeight(scale_state(), last_reading)
    if not weight:
        return {'mode': mode, 'message': message}
    # A repeated tap on the same settled hold returns its reading instead of adding another.
    if last_reading and last_reading['hold_start'] == weight['hold_start']:
        return {'mode': 'recorded', 'reading_id': last_reading['id'], 'message': ''}
    row = appendLedger({'kind': 'reading', 'tag': tag, 'item_key': container['item_key'],
                        'scale_g': f'{weight["scale_g"]:.1f}', 'base_g': f'{weight["base_g"]:.1f}',
                        'gross_g': f'{weight["gross_g"]:.1f}', 'hold_start': f'{weight["hold_start"]:.3f}'})
    if abs(weight['base_g']) > ZERO_G:
        message = f'The scale read {weight["base_g"]:g} g without this container. If something else was on it, void this reading.'
    return {'mode': 'recorded', 'reading_id': row['id'], 'message': message}


def validNote(note):
    return isinstance(note, str) and len(note.strip()) <= 64 and note.strip().isprintable()


def validEmptyGrams(value):
    return type(value) in (int, float) and 0 <= value <= MAX_EMPTY_G


def applyContainerControl(body, scale_state):
    if not isinstance(body, dict):
        return 400, {'error': 'Supply a container action.'}
    action = body.get('action')
    if action == 'list':
        return 200, {'containers': containerList(readContainers())}
    tag = body.get('tag')
    if not isinstance(tag, str) or not re.fullmatch(r'[a-z0-9][a-z0-9:.-]{0,79}', tag):
        return 400, {'error': 'Invalid NFC tag ID.'}
    if action not in ('lookup', 'tap', 'pair', 'update', 'void'):
        return 400, {'error': 'Supply a container action.'}
    if tag in water.readWaterJson(desk_water.containers_path, {}):
        return 200, {'tag': tag, 'desk_water': True}
    containers = readContainers()
    reply = {'tag': tag, 'mode': 'ready', 'message': ''}
    if action == 'pair':
        item_key = body.get('item_key')
        empty_g = body.get('empty_g')
        if tag in containers:
            return 400, {'error': 'This tag is already paired.'}
        if not isinstance(item_key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', item_key):
            return 400, {'error': 'Supply the pantry item key.'}
        if not validNote(body.get('note', '')):
            return 400, {'error': 'Keep the container note to 64 characters.'}
        if empty_g != None and not validEmptyGrams(empty_g):
            return 400, {'error': f'Enter an empty weight from 0 to {MAX_EMPTY_G:g} g.'}
        appendLedger({'kind': 'pair', 'tag': tag, 'item_key': item_key, 'note': body.get('note', '').strip(),
                      'empty_g': '' if empty_g == None else f'{empty_g:.1f}'})
        containers = readContainers()
        reply = recordReading(containers, tag, scale_state)
    elif tag not in containers:
        reply['mode'] = 'unpaired'
    elif action == 'lookup':
        # Pairing asks whether a tag is new without weighing anything.
        reply['mode'] = 'paired'
    elif action == 'tap':
        reply = recordReading(containers, tag, scale_state)
    elif action == 'update':
        note = body.get('note')
        empty_g = body.get('empty_g')
        if not note and empty_g == None:
            return 400, {'error': 'Supply a new note or empty weight.'}
        if note and not validNote(note):
            return 400, {'error': 'Keep the container note to 64 characters.'}
        if empty_g != None and not validEmptyGrams(empty_g):
            return 400, {'error': f'Enter an empty weight from 0 to {MAX_EMPTY_G:g} g.'}
        appendLedger({'kind': 'update', 'tag': tag, 'note': note.strip() if note else '',
                      'empty_g': f'{empty_g:.1f}' if empty_g != None else ''})
    elif action == 'void':
        voidable = [reading['id'] for reading in containers[tag]['readings'] if not reading['voided']]
        if body.get('reading_id') not in voidable:
            return 400, {'error': 'That reading is already voided or does not belong to this container.'}
        appendLedger({'kind': 'void', 'tag': tag, 'ref_id': body['reading_id']})
        reply['message'] = 'Reading voided.'
    reply['tag'] = tag
    reply['containers'] = containerList(readContainers())
    return 200, reply
