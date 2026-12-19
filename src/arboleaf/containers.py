import csv
import math
import os
import re
import time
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
# A reading weighs the container as the rise from the settled hold before it to its own settled
# hold. A tare, reset or power cycle shifts both holds alike, so the scale's zero doesn't matter.
ledger_path = f'{water.state_dir}/container-readings.csv'
LEDGER_COLUMNS = ['id', 'at', 'kind', 'tag', 'item_key', 'note', 'empty_g', 'scale_g', 'base_g', 'gross_g', 'hold_start', 'ref_id']
# The container must rise at least this far above the settled hold before it.
MIN_STEP_G = 5.0
# The hold before the container is expected at zero; further off, the reading is kept with a warning.
ZERO_G = water.REZERO_G
MAX_EMPTY_G = 20000.0
RECENT_READINGS = 5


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


def stepWeight(state):
    # The container's settled hold and the settled hold before it, or an error message.
    current = desk_water.settledWeight(state)
    if not current:
        return None, 'Put the container on the scale and let its weight settle.'
    history = state['history']
    lowest_between = math.inf
    for hold in reversed(history[:-1]):
        if not water.holdSettled(hold):
            lowest_between = min(lowest_between, hold['mean'])
            continue
        # A brief lower hold after this one means the scale was emptied too quickly to settle.
        if lowest_between < hold['mean'] - water.MIN_SIP_G:
            break
        gross_g = round(current['grams'] - hold['mean'], 1)
        if gross_g < MIN_STEP_G:
            break
        return {'scale_g': current['grams'], 'base_g': round(hold['mean'], 1), 'gross_g': gross_g,
                'hold_start': round(current['hold_start'], 3)}, ''
    return None, 'Lift the container, let the empty scale settle, then put it back.'


def recordReading(containers, tag, scale_state):
    container = containers[tag]
    weight, error = stepWeight(scale_state())
    if not weight:
        return {'mode': 'waiting', 'message': error}
    # A repeated tap on the same settled hold returns its reading instead of adding another.
    for reading in container['readings']:
        if reading['hold_start'] == weight['hold_start'] and not reading['voided']:
            return {'mode': 'recorded', 'reading_id': reading['id'], 'message': ''}
    row = appendLedger({'kind': 'reading', 'tag': tag, 'item_key': container['item_key'],
                        'scale_g': f'{weight["scale_g"]:.1f}', 'base_g': f'{weight["base_g"]:.1f}',
                        'gross_g': f'{weight["gross_g"]:.1f}', 'hold_start': f'{weight["hold_start"]:.3f}'})
    message = ''
    if abs(weight['base_g']) > ZERO_G:
        message = f'The scale read {weight["base_g"]:g} g before this container. If something else was on it, void this reading.'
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
