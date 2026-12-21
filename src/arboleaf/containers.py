import csv
import os
import re
import time
import uuid

import desk_water
import water

# Pantry containers with NFC tags. Every pairing, change and weighing is a row in ledger_path,
# which only grows: a wrong reading is voided by a later row that names it, never edited. The
# container list is rebuilt from the ledger, so the ledger alone holds the whole history. The site
# sends the item's name with each request; a changed name is recorded as an update.
#
#   pair     tag, item_key, name (the item's name on the site), note (which container, e.g.
#            'IKEA jar'), empty_g (blank when unknown)
#   update   tag and the fields that changed (blank fields keep their value)
#   reading  tag, item_key, scale_g, base_g, gross_g, hold_start
#   void     tag, ref_id (the voided reading)
#
# A reading weighs the container against the empty scale before it, or against its own last
# reading when it stayed on the scale. A tare, reset or power cycle shifts both holds alike, so
# the scale's zero doesn't matter.
ledger_path = f'{water.state_dir}/container-readings.csv'
LEDGER_COLUMNS = ['id', 'at', 'kind', 'tag', 'item_key', 'note', 'empty_g', 'scale_g', 'base_g', 'gross_g', 'hold_start', 'ref_id', 'name']
# The empty scale must be at least this much lighter than the container on it.
MIN_STEP_G = 5.0
# The hold before the container is expected at zero; further off, the reading is kept with a warning.
ZERO_G = water.REZERO_G
MAX_EMPTY_G = 20000.0
# A hold this close to the container's last weight is taken to be the container itself.
SAME_CONTAINER_G = 5.0
RECENT_READINGS = 5
# A scan weighs only a weight that arrived within FRESH_SECONDS; otherwise it just opens the item, so
# a jar left on the scale or a stray drawer weight isn't recorded. Holds within DRIFT_G of the
# current one count as the same weight.
FRESH_SECONDS = 30.0
DRIFT_G = 0.5


def readLedger():
    # Rows written before a column was added are short; the missing fields read as blank.
    rows = water.readRows(ledger_path)
    ledger = []
    for row in rows[1:]:
        ledger.append(dict(zip(LEDGER_COLUMNS, row + ['']*(len(LEDGER_COLUMNS) - len(row)))))
    return ledger


def upgradeLedgerHeader():
    # Columns are only ever added at the end, so an older header is replaced and the rows stay.
    if not os.access(ledger_path, os.F_OK):
        return
    handle = open(ledger_path, newline='')
    header = handle.readline()
    rest = handle.read()
    handle.close()
    if header.rstrip('\n') == ','.join(LEDGER_COLUMNS):
        return
    temporary = ledger_path + '.upgrade'
    handle = open(temporary, 'w', newline='')
    handle.write(','.join(LEDGER_COLUMNS) + '\n' + rest)
    handle.close()
    os.replace(temporary, ledger_path)


def appendLedger(row):
    upgradeLedgerHeader()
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
            containers[tag] = {'tag': tag, 'item_key': row['item_key'], 'name': row['name'], 'note': row['note'],
                               'empty_g': optionalGrams(row['empty_g']), 'paired_at': row['at'], 'readings': []}
        elif row['kind'] == 'update':
            if row['note']:
                containers[tag]['note'] = row['note']
            if row['name']:
                containers[tag]['name'] = row['name']
            if row['empty_g']:
                containers[tag]['empty_g'] = float(row['empty_g'])
        elif row['kind'] == 'note':
            # A note row sets the note outright, so a blank one clears it.
            containers[tag]['note'] = row['note']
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
    return {'tag': container['tag'], 'item_key': container['item_key'], 'name': container['name'], 'note': container['note'],
            'empty_g': container['empty_g'], 'paired_at': container['paired_at'], 'readings': recent}


def containerList(containers):
    return [containerSummary(container) for container in containers.values()]


def containerHistory(container):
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
            'name': container['name'] or container['item_key'], 'note': container['note'],
            'empty_g': container['empty_g'], 'paired_at': container['paired_at'], 'readings': history}


def inventory():
    return [containerHistory(container) for container in readContainers().values()]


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
    # The container's weight from its settled hold, measured against the hold of its last reading
    # when it never left the scale since, or else against the empty scale (the last hold at least
    # MIN_STEP_G lighter). Both are differences, so the scale's zero doesn't matter. Brief holds
    # count: every hold is made of frames the scale itself marked stable.
    current, settled = currentHold(state)
    if not current:
        return None, 'waiting', 'Put the container on the scale.'
    if not settled:
        return None, 'settling', 'Waiting for the weight to settle…'
    scale_g = round(current['mean'], 1)
    weight = {'scale_g': scale_g, 'hold_start': round(current['start'], 3)}
    for hold in reversed(state['history'][:-1]):
        # Checked first: filling on the scale makes the last reading's hold lighter, not the empty scale.
        if last_reading and round(hold['start'], 3) == last_reading['hold_start']:
            weight['gross_g'] = round(last_reading['gross_g'] + current['mean'] - last_reading['scale_g'], 1)
            weight['base_g'] = round(scale_g - weight['gross_g'], 1)
            return weight, 'recorded', ''
        if hold['mean'] <= current['mean'] - MIN_STEP_G:
            weight['base_g'] = round(hold['mean'], 1)
            weight['gross_g'] = round(current['mean'] - hold['mean'], 1)
            # A lighter hold off zero that weighs what the container last did is the container itself,
            # put down without a scan and then filled.
            if last_reading and abs(hold['mean']) > ZERO_G and abs(hold['mean'] - last_reading['gross_g']) <= SAME_CONTAINER_G:
                weight['gross_g'] = round(last_reading['gross_g'] + current['mean'] - hold['mean'], 1)
                weight['base_g'] = round(scale_g - weight['gross_g'], 1)
            return weight, 'recorded', ''
    return None, 'waiting', 'Lift the container off the scale for a moment, put it back and scan again.'


def weightArrivedAt(state):
    # When the current weight arrived: the start of the run of holds, back from the current one,
    # that stay within DRIFT_G of it.
    current = state['history'][-1]
    arrived_at = current['start']
    for hold in reversed(state['history'][:-1]):
        if abs(hold['mean'] - current['mean']) > DRIFT_G:
            break
        arrived_at = hold['start']
    return arrived_at


def recordReading(containers, tag, scale_state, force):
    container = containers[tag]
    last_reading = latestReading(container)
    state = scale_state()
    weight, mode, message = stepWeight(state, last_reading)
    if not weight:
        return {'mode': mode, 'message': message}
    # A repeated tap on the same settled hold returns its reading instead of adding another.
    if last_reading and last_reading['hold_start'] == weight['hold_start']:
        return {'mode': 'recorded', 'reading_id': last_reading['id'], 'message': ''}
    if not force and time.time() - weightArrivedAt(state) > FRESH_SECONDS:
        return {'mode': 'unchanged', 'message': f'Not weighed: the scale has not changed in {FRESH_SECONDS:g} s.'}
    if container['empty_g'] != None and weight['gross_g'] < container['empty_g'] - SAME_CONTAINER_G:
        return {'mode': 'too_light', 'message': f'Not weighed: {weight["gross_g"]:g} g is below the container\'s empty weight of {container["empty_g"]:g} g.'}
    row = appendLedger({'kind': 'reading', 'tag': tag, 'item_key': container['item_key'],
                        'scale_g': f'{weight["scale_g"]:.1f}', 'base_g': f'{weight["base_g"]:.1f}',
                        'gross_g': f'{weight["gross_g"]:.1f}', 'hold_start': f'{weight["hold_start"]:.3f}'})
    if abs(weight['base_g']) > ZERO_G:
        message = f'The scale read {weight["base_g"]:g} g without this container. If something else was on it, void this reading.'
    return {'mode': 'recorded', 'reading_id': row['id'], 'message': message}


def validName(name):
    return isinstance(name, str) and 0 < len(name.strip()) <= 120 and name.strip().isprintable()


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
    # A name the ledger can't hold is ignored rather than failing the weighing.
    name = body.get('name') if validName(body.get('name')) else None
    containers = readContainers()
    container = containers.get(tag)
    # A request about this container's own item carries the item's current name.
    if container and name and body.get('item_key') == container['item_key'] and name.strip() != container['name']:
        appendLedger({'kind': 'update', 'tag': tag, 'name': name.strip()})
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
        appendLedger({'kind': 'pair', 'tag': tag, 'item_key': item_key, 'name': name.strip() if name else '', 'note': body.get('note', '').strip(),
                      'empty_g': '' if empty_g == None else f'{empty_g:.1f}'})
        containers = readContainers()
        # Pairing happens at the scale on purpose, so a jar already sitting there is weighed.
        reply = recordReading(containers, tag, scale_state, True)
    elif tag not in containers:
        reply['mode'] = 'unpaired'
    elif action == 'lookup':
        # Pairing asks whether a tag is new without weighing anything.
        reply['mode'] = 'paired'
    elif action == 'tap':
        reply = recordReading(containers, tag, scale_state, body.get('force') == True)
    elif action == 'update':
        has_note = 'note' in body
        note = body.get('note')
        empty_g = body.get('empty_g')
        if not has_note and empty_g == None:
            return 400, {'error': 'Supply a new note or empty weight.'}
        if has_note and not validNote(note):
            return 400, {'error': 'Keep the container note to 64 characters.'}
        if empty_g != None and not validEmptyGrams(empty_g):
            return 400, {'error': f'Enter an empty weight from 0 to {MAX_EMPTY_G:g} g.'}
        if has_note:
            appendLedger({'kind': 'note', 'tag': tag, 'note': note.strip()})
            reply['message'] = 'Note saved.'
        if empty_g != None:
            appendLedger({'kind': 'update', 'tag': tag, 'empty_g': f'{empty_g:.1f}'})
    elif action == 'void':
        voidable = [reading['id'] for reading in containers[tag]['readings'] if not reading['voided']]
        if body.get('reading_id') not in voidable:
            return 400, {'error': 'That reading is already voided or does not belong to this container.'}
        appendLedger({'kind': 'void', 'tag': tag, 'ref_id': body['reading_id']})
        reply['message'] = 'Reading voided.'
    reply['tag'] = tag
    reply['containers'] = containerList(readContainers())
    return 200, reply
