import re
import time
import uuid

import water

containers_path = f'{water.state_dir}/water-containers.json'
# Per bottle: the empty weight and how much water fills it, to draw its level. Either may be unset.
bottles_path = f'{water.state_dir}/water-bottles.json'
pending_weight = None
last_tap = {'tag': '', 'at': 0}
TAP_INTERVAL = 1.5
LIVE_SECONDS = 3


def bottleList(containers, sessions):
    # Every paired bottle with its settings and latest weight, for the Inventory tab.
    settings = water.readWaterJson(bottles_path, {})
    bottles = []
    for tag, name in containers.items():
        weights = water.knownWeights(tag, sessions)
        bottle = {'tag': tag, 'name': name, 'empty_g': None, 'full_ml': None,
                  'latest_g': weights[0]['grams'] if weights else None, 'latest_at': weights[0]['at'] if weights else None}
        bottle.update(settings.get(tag, {}))
        bottles.append(bottle)
    return bottles


def waterReply(tag='', message='', mode='ready', measurement=None):
    sessions = water.readSessions()
    containers = water.readWaterJson(containers_path, {})
    active = sessions[-1] if sessions and sessions[-1]['ended_at'] == None else None
    if not tag and active:
        tag = active['tag']
    if not tag:
        for session in reversed(sessions):
            if session['tag']:
                tag = session['tag']
                break
    weights = water.knownWeights(tag, sessions) if tag else []
    if measurement:
        weights = pending_weight['weights']
    settings = water.readWaterJson(bottles_path, {}).get(tag, {})
    return {'tag': tag, 'name': containers.get(tag, ''), 'recording': active != None,
            'active_tag': active['tag'] if active else '',
            'active_name': containers.get(active['tag'], '') if active else '',
            'weights': weights, 'empty_g': settings.get('empty_g'), 'full_ml': settings.get('full_ml'),
            'bottles': bottleList(containers, sessions),
            'mode': mode, 'message': message, 'measurement': measurement}


def optionalAmount(value):
    # A bottle setting: blank clears it, otherwise a number from 0 to 5000.
    if value == None or value == '':
        return None, True
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 5000:
        return None, False
    return round(float(value), 1), True


def validContainerName(name):
    return isinstance(name, str) and 0 < len(name.strip()) <= 64 and name.strip().isprintable()


def saveBottle(tag, body):
    empty_g, empty_ok = optionalAmount(body.get('empty_g'))
    full_ml, full_ok = optionalAmount(body.get('full_ml'))
    if not empty_ok or not full_ok or full_ml == 0:
        return 400, {'error': 'Enter an empty weight and a full amount from 0 to 5000, or leave them blank.'}
    if 'name' in body:
        if not validContainerName(body['name']):
            return 400, {'error': 'Enter a container name of up to 64 characters.'}
        containers = water.readWaterJson(containers_path, {})
        containers[tag] = body['name'].strip()
        water.writeWaterJson(containers_path, containers)
    settings = water.readWaterJson(bottles_path, {})
    settings[tag] = {'empty_g': empty_g, 'full_ml': full_ml}
    water.writeWaterJson(bottles_path, settings)
    return 200, waterReply('', 'Bottle saved.')


def settledWeight(state):
    if not state['connected'] or not state['history'] or not state['live_values']:
        return None
    current = state['history'][-1]
    frame = state['live_values'][-1]
    if frame['unit'] != 'g' or not frame['flags'] & 0x08 or current.get('closed'):
        return None
    if frame['time'] != current['end'] or time.time() - current['end'] > LIVE_SECONDS:
        return None
    if not water.holdSettled(current):
        return None
    return {'grams': round(current['mean'], 1), 'hold_start': current['start']}


def checkWeight(tag, scale_state, auto_start):
    global pending_weight
    pending_weight = None
    reply = waterReply(tag)
    if reply['recording']:
        if reply['active_tag'] == tag:
            reply['message'] = 'Desk water is already recording.'
        else:
            reply['message'] = 'End the current desk-water session before starting another.'
        return reply
    measurement = settledWeight(scale_state())
    if not measurement:
        return waterReply(tag, 'Put the container on the scale and let its weight settle.', 'waiting')
    weights = reply['weights']
    if auto_start and weights and round(abs(weights[0]['grams'] - measurement['grams']), 1) < water.MIN_SIP_G:
        water.startSession(tag, measurement['grams'])
        return waterReply(tag, 'Desk water started.')
    measurement['id'] = uuid.uuid4().hex
    pending_weight = {'tag': tag, 'measurement': measurement, 'weights': weights}
    reply['mode'] = 'choose'
    reply['measurement'] = measurement
    return reply


def finishWeight(tag, body, scale_state):
    global pending_weight
    if not pending_weight or pending_weight['tag'] != tag or pending_weight['measurement']['id'] != body.get('measurement'):
        return checkWeight(tag, scale_state, False)
    if body['action'] == 'cancel':
        pending_weight = None
        return waterReply(tag, 'Desk water remains off.')
    offered = pending_weight['measurement']
    current = settledWeight(scale_state())
    if water.readSession() or not current or offered['hold_start'] != current['hold_start'] or round(abs(offered['grams'] - current['grams']), 1) >= water.MIN_SIP_G:
        return checkWeight(tag, scale_state, False)
    manual_ml = None
    if body['action'] == 'log':
        for weight in pending_weight['weights']:
            if weight['id'] == body.get('reference'):
                manual_ml = round(weight['grams'] - offered['grams'], 1)
                break
        if manual_ml == None or manual_ml < water.MIN_SIP_G:
            return waterReply(tag, 'Choose a saved weight that is heavier than the current weight.', 'choose', offered)
    # Small fluctuations after the preview count as the same settled weight and use the shown amount.
    water.startSession(tag, offered['grams'], manual_ml)
    pending_weight = None
    message = f'{manual_ml:g} mL queued. Desk water started.' if manual_ml else 'New anchor saved. Desk water started.'
    return waterReply(tag, message)


def applyWaterControl(body, scale_state):
    global pending_weight
    if not isinstance(body, dict):
        return 400, {'error': 'Supply a desk-water action.'}
    action = body.get('action')
    tag = body.get('tag', '')
    if not isinstance(tag, str) or (tag and not re.fullmatch(r'[a-z0-9][a-z0-9:.-]{0,79}', tag)):
        return 400, {'error': 'Invalid NFC tag ID.'}
    if action == 'status':
        if body.get('recording_only') == True:
            # The page polls this every few seconds; the latest weight draws the desk flask's water level.
            reply = waterReply(tag)
            latest_g = reply['weights'][0]['grams'] if reply['weights'] else None
            return 200, {'recording': reply['recording'], 'active_tag': reply['active_tag'], 'latest_g': latest_g,
                         'empty_g': reply['empty_g'], 'full_ml': reply['full_ml']}
        return 200, waterReply(tag)
    if not tag or action not in ('tap', 'start', 'stop', 'register', 'check', 'anchor', 'log', 'cancel', 'bottle'):
        return 400, {'error': 'Supply a tag and a desk-water action.'}
    containers = water.readWaterJson(containers_path, {})
    if action == 'register' and tag not in containers:
        name = body.get('name')
        if not validContainerName(name):
            return 400, {'error': 'Enter a container name of up to 64 characters.'}
        containers[tag] = name.strip()
        water.writeWaterJson(containers_path, containers)
    if tag not in containers:
        return 200, waterReply(tag, 'Name this container to pair its NFC tag.', 'unpaired')
    if action == 'bottle':
        return saveBottle(tag, body)
    if action == 'tap':
        now = time.monotonic()
        if last_tap['tag'] == tag and now - last_tap['at'] < TAP_INTERVAL:
            return 200, {'ignored': True}
        last_tap.update({'tag': tag, 'at': now})
    if action in ('tap', 'stop'):
        active = water.readSession()
        if active:
            if action == 'stop' and active['tag'] != tag:
                return 200, waterReply(tag, 'Stop the session from the recording bottle.')
            if active['tag'] and active['tag'] != tag:
                return 200, waterReply(tag, 'Tap the recording container’s tag to end its session first.')
            water.endSession()
            pending_weight = None
            return 200, waterReply(tag, 'Desk water ended. The scale is ready for other items.')
        if action == 'stop':
            return 200, waterReply(tag, 'Desk water is already off.')
        # Repeated taps while choosing should leave the same comparison available.
        if pending_weight and pending_weight['tag'] == tag:
            return 200, waterReply(tag, '', 'choose', pending_weight['measurement'])
        return 200, checkWeight(tag, scale_state, True)
    if action in ('start', 'register', 'check'):
        return 200, checkWeight(tag, scale_state, True)
    return 200, finishWeight(tag, body, scale_state)
