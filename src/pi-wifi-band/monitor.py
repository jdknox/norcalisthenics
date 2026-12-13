import json
import os
import subprocess
import sys
import time
from datetime import datetime


SCAN_RETRY_SECONDS = 300
WPA_COMMAND = ['/sbin/wpa_cli', '-i', 'wlan0']


def bandForFrequency(frequency):
    if not frequency:
        return 'disconnected'
    if 2400 <= frequency < 2500:
        return '2.4 GHz'
    if 5000 <= frequency < 5900:
        return '5 GHz'
    return 'other band'


def describeFrequency(frequency):
    band = bandForFrequency(frequency)
    if band == '2.4 GHz':
        channel = 14 if frequency == 2484 else (frequency - 2407)//5
    elif band == '5 GHz':
        channel = (frequency - 5000)//5
    elif frequency:
        return f'{frequency} MHz'
    else:
        return band
    return f'{band}, channel {channel} ({frequency} MHz)'


def readFrequency():
    status = subprocess.check_output(WPA_COMMAND + ['status'], text=True, timeout=5)
    values = dict(line.split('=', 1) for line in status.splitlines() if '=' in line)
    if values['wpa_state'] != 'COMPLETED':
        return 0
    return int(values['freq'])


def readState(path):
    if not os.access(path, os.F_OK):
        return {'frequency': None, 'consecutive': 0, 'fallback': False, 'last_scan': None}
    handle = open(path, encoding='utf-8')
    state = json.load(handle)
    handle.close()
    return state


def saveState(path, state):
    pending = path + '.tmp'
    handle = open(pending, 'w', encoding='utf-8')
    json.dump(state, handle)
    handle.close()
    os.replace(pending, path)


def recordReading(state, frequency, now):
    previous = state['frequency']
    previous_band = bandForFrequency(previous)
    band = bandForFrequency(frequency)
    changed = previous == None or previous_band != band
    state['frequency'] = frequency
    state['consecutive'] = 1 if changed else state['consecutive'] + 1

    alert = ''
    scan = False
    if band == '2.4 GHz' and state['consecutive'] >= 2:
        if not state['fallback']:
            state['fallback'] = True
            alert = 'Wi-Fi fell back to'
        if state['last_scan'] == None or now - state['last_scan'] >= SCAN_RETRY_SECONDS:
            state['last_scan'] = now
            scan = True
    elif band == '5 GHz' and state['consecutive'] >= 2 and state['fallback']:
        state['fallback'] = False
        state['last_scan'] = None
        alert = 'Wi-Fi recovered to'
    return changed, alert, scan


def main():
    state_path = sys.argv[1]
    frequency = readFrequency()
    state = readState(state_path)
    changed, alert, scan = recordReading(state, frequency, time.monotonic())
    saveState(state_path, state)

    description = describeFrequency(frequency)
    if changed:
        print(f'wlan0 band: {description}', flush=True)
    message = ''
    if alert:
        timestamp = datetime.now().astimezone().isoformat(timespec='seconds')
        message = f'{timestamp} Pi {alert} {description}'
        priority = '<4>' if state['fallback'] else '<6>'
        print(priority + message, flush=True)
    if scan:
        response = subprocess.check_output(WPA_COMMAND + ['scan'], text=True, timeout=5).strip()
        priority = '<6>' if response == 'OK' else '<4>'
        print(f'{priority}Wi-Fi recovery scan: {response}', flush=True)
    if message:
        subprocess.run(['/usr/bin/wall', '--timeout', '2', message], check=True, timeout=5)


if __name__ == '__main__':
    main()
