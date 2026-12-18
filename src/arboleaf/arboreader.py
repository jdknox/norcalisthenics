import csv
import ctypes
import errno
import json
import math
import os
import select
import signal
import struct
import time

import water

# Linux only. Talks ATT directly over an L2CAP socket. No BLE library, no objects, no callbacks.

AF_BLUETOOTH = 31
SOCK_SEQPACKET = 5
SOCK_NONBLOCK = 0o4000
BTPROTO_L2CAP = 0
ATT_CID = 4
BDADDR_LE_PUBLIC = 1
BDADDR_LE_RANDOM = 2
SOL_SOCKET = 1
SO_ERROR = 4

SCALE_ADDR = 'FF:03:00:76:17:42'
# The top two bits (11) look like a random static address, but BlueZ on the Pi lists the scale
# as public and only connects with that type.
SCALE_ADDR_TYPE = BDADDR_LE_PUBLIC
CCCD_HANDLE = 0x0013
WRITE_HANDLE = 0x0015
NOTIFY_HANDLE = 0x0012
# Standard Battery Service (0x180F, handles 0x0004-0x0006): Battery Level (0x2A19), read-only, one
# byte of percent. The app never reads it; the logger reads it on connect and every BATTERY_SECONDS
# (often, while looking for a charging indicator).
BATTERY_LEVEL_HANDLE = 0x0006
# Vendor service 0xAE00: AE01 (0x0082, write only) and AE02 (0x0084, notify only, CCCD 0x0085). The
# app uses neither. The logger subscribes to AE02 and logs what it sends, looking for a charging
# state; it never writes AE01.
AE02_CCCD_HANDLE = 0x0085
BATTERY_SECONDS = 60
DEFAULT_TIMEOUT_SECONDS = 1800  # 30 min, the 19 05 0E 10 3C the app sent in the first capture
# Tested: the scale ignores timeouts outside 120-1800 s and keeps its previous one.
MIN_TIMEOUT_SECONDS = 120
MAX_TIMEOUT_SECONDS = 1800
# With keep_alive on, the timeout command is resent this often to restart the scale's countdown.
KEEP_ALIVE_SECONDS = 60
# Below this battery level keep-alive pauses for the rest of the connection, so the scale's own
# auto-off countdown (30 min when always on) runs out and powers it off. The setting stays as it is.
LOW_BATTERY_PERCENT = 90

ATT_READ_REQ = 0x0A
ATT_READ_RSP = 0x0B
ATT_WRITE_REQ = 0x12
ATT_WRITE_CMD = 0x52
ATT_NOTIFY = 0x1B

# Byte 7 of a weight frame; only g is confirmed (see the protocol notes below).
UNIT_NAMES = {0x01: 'g', 0x02: 'ml', 0x04: 'oz', 0x08: 'lb:oz', 0x10: 'milk ml'}

HISTORY_LENGTH = 40
LIVE_LENGTH = 24
RETRY_SECONDS = 1

# ---------------------------------------------------------------------------
# Arboleaf CK10G (BLE name "QN-KS") notification protocol
#
# Framing (all messages):
#   [type] [total length] [payload ...] [checksum]
#   checksum = sum(all preceding bytes) & 0xFF
#
# Weight frame (type 0x10, 18 bytes):
#   byte  0     0x10  type
#   byte  1     0x12  total length (18)
#   bytes 2-6   00 6C 01 02 05  constant
#   byte  7     unit, one-hot bitmask
#   byte  8     flags
#   bytes 9-10  weight magnitude, big-endian u16
#   byte  11    format flags
#   bytes 12-16 1F [timeout hi] [timeout lo] 02 01
#               bytes 13-14 = current auto-off timeout, big-endian u16, half-seconds
#   byte  17    checksum
#
# Byte 7, unit:
#   0x01  g        (confirmed)
#   0x02  ml       (probable, from QN SDK unit order)
#   0x04  oz       (probable)
#   0x08  lb:oz    (probable)
#   0x10  milk ml  (probable)
#
# Byte 8, flags:
#   bit 0  0x01  tare active
#   bit 1  0x02  negative (weight is sign-magnitude, not two's complement)
#   bit 2  0x04  unknown, maybe overload
#   bit 3  0x08  stable
#   bit 4  0x10  set below 1 kg in grams, clear at 1 kg and above
#   bits 5-7     always set so far
#   e.g. F0 live <1kg, F8 stable, F9 stable+tared,
#        FB stable+tared+negative, E8 stable >=1kg
#
# Byte 11, format:
#   bit 6  0x40  set: value in tenths (7E); clear: whole units (3E)
#                grams switch to whole units at 1000 g
#
#
# Decode:
#   value = (b[9] << 8) | b[10]
#   if b[8] & 0x02: value = -value
#   if b[11] & 0x40: value = value/10
#
# Other messages:
#   15 04 01 1A      tare button pressed (type 0x15, event 01); not a charger signal
#   20 04 01 25      acknowledges the 19 auto-off command: 2-3 copies about 0.44 s apart after each
#                    one (on connect, keep-alive resend, dashboard change); none after a battery read
# Battery: the Battery Level read always answers 100%, even seconds before the scale shows "Lo" and
# powers off (2026-12-18), and no frame bit changed; no charger plug/unplug message found yet.
#
# Commands (written to handle 0x0015):
#   19 05 HH LL CK   set auto-off timeout, HHLL = half-seconds big-endian
#                    (0E10 = 3600 = 30 min); the app sends it on every connect
#                    accepted range 120-1800 s; values outside it (0, 7FFF)
#                    are ignored and the previous timeout stays
#                    resending it restarts the countdown
#
# ATT handles (from btsnoop):
#   0x0012  notify value (weight frames)
#   0x0013  CCCD, write 01 00 to enable notifications
#   0x0015  write (commands)
#   0x0006  Battery Level (0x2A19), read
#
# Power: the auto-off countdown runs even while connected; when it expires
# the scale powers off and drops the link (reason 0x13, remote user
# terminated). Resending the timeout command restarts the countdown;
# keep-alive resends it every KEEP_ALIVE_SECONDS.
# A powered-off scale doesn't advertise, so it can't be woken over BLE.
# ---------------------------------------------------------------------------

# The dashboard reads this file; updated_at doubles as the logger heartbeat.
runtime_dir = os.environ.get('ARBOLEAF_RUNTIME_DIR', f'/dev/shm/norcalisthenics-arboleaf-{os.getuid()}')
state_path = f'{runtime_dir}/state.json'
# The dashboard writes {'connect': false} here to free the scale for the phone app; no file means connect.
control_path = f'{runtime_dir}/control.json'
# Dashboard choices that must survive a reboot, unlike the runtime files above.
settings_path = os.path.expanduser('~/.local/state/norcalisthenics-arboleaf/settings.json')

# Every finished hold, one CSV per local day, for the dashboard's list of today's holds.
holds_dir = os.path.expanduser(os.environ.get('ARBOLEAF_HOLDS_DIR', '~/.local/share/norcalisthenics/kitchen-scale'))
HOLD_COLUMNS = ['start', 'end', 'mean_g', 'sd_g', 'frames', 'sip_ml', 'sip_id']

libc = ctypes.CDLL(None, use_errno=True)


def sockaddrL2(addr_text, addr_type):
    addr_bytes = bytes(reversed(bytes.fromhex(addr_text.replace(':', ''))))
    return struct.pack('<HH6sHBx', AF_BLUETOOTH, 0, addr_bytes, ATT_CID, addr_type)


def check(result, what):
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, f'{what}: {os.strerror(error)}')
    return result


def writeJson(path, value):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    handle = open(f'{path}.tmp', 'w')
    json.dump(value, handle)
    handle.close()
    os.replace(f'{path}.tmp', path)


def publishState(state):
    state['updated_at'] = time.time()
    writeJson(state_path, state)


def writeControl(connect):
    writeJson(control_path, {'connect': connect})


def connectWanted():
    if not os.access(control_path, os.F_OK):
        return True
    handle = open(control_path)
    control = json.load(handle)
    handle.close()
    return control['connect']


def readSettings():
    if not os.access(settings_path, os.F_OK):
        return {'timeout_seconds': DEFAULT_TIMEOUT_SECONDS, 'keep_alive': False}
    handle = open(settings_path)
    settings = json.load(handle)
    handle.close()
    # Files saved before keep-alive existed only hold timeout_seconds.
    if 'keep_alive' not in settings:
        settings['keep_alive'] = False
    return settings


def writeSettings(timeout_seconds, keep_alive):
    writeJson(settings_path, {'timeout_seconds': timeout_seconds, 'keep_alive': keep_alive})


def openAtt(addr_text, addr_type):
    # Non-blocking so the heartbeat keeps going while the kernel waits for the scale to advertise.
    fd = check(libc.socket(AF_BLUETOOTH, SOCK_SEQPACKET | SOCK_NONBLOCK, BTPROTO_L2CAP), 'socket')
    local = sockaddrL2('00:00:00:00:00:00', BDADDR_LE_PUBLIC)
    check(libc.bind(fd, local, len(local)), 'bind')
    remote = sockaddrL2(addr_text, addr_type)
    connect_error = 0
    if libc.connect(fd, remote, len(remote)) < 0:
        connect_error = ctypes.get_errno()
    if connect_error == errno.EINPROGRESS:
        connect_error = 0
    return fd, connect_error


def timeoutCommand(seconds):
    half_seconds = seconds*2
    body = bytes([0x19, 0x05, half_seconds >> 8, half_seconds & 0xFF])
    return body + bytes([sum(body) & 0xFF])


def waitConnected(fd, state):
    while True:
        if not connectWanted():
            return errno.ECANCELED
        unused_read, writable, failed = select.select([], [fd], [fd], 1.0)
        if writable or failed:
            break
        publishState(state)
    value = ctypes.c_int(0)
    size = ctypes.c_uint32(ctypes.sizeof(value))
    check(libc.getsockopt(fd, SOL_SOCKET, SO_ERROR, ctypes.byref(value), ctypes.byref(size)), 'getsockopt')
    return value.value


# Every PDU sent or received since the logger started, newest first, for the dashboard's debug
# panel: received weight frames, other received messages and sent messages in separate lists, each
# in order of arrival. Only a weight frame identical to the one just before it adds to that row's
# count instead of a new row; every other message gets its own row. At about one message every
# 2 s, MESSAGES_LENGTH rows of received messages cover about 5 minutes.
MESSAGES_LENGTH = 150
messages = []
frames = []
sent = []


def recordMessage(direction, pdu):
    text = direction + ' ' + pdu.hex(' ')
    now = time.time()
    is_frame = direction == 'rx' and len(pdu) > 3 and pdu[0] == ATT_NOTIFY and pdu[1] | (pdu[2] << 8) == NOTIFY_HANDLE and pdu[3] == 0x10
    rows = messages
    if direction == 'tx':
        rows = sent
    elif is_frame:
        rows = frames
    if is_frame and rows and rows[0]['text'] == text:
        rows[0]['count'] += 1
        rows[0]['last'] = now
        return
    rows.insert(0, {'text': text, 'count': 1, 'first': now, 'last': now})
    del rows[MESSAGES_LENGTH:]


def readPdu(fd, state):
    # The scale streams repeated frames, so the heartbeat can't wait for an idle socket.
    while True:
        # An empty read means a closed link, which is how the session ends when the dashboard releases the scale.
        if not connectWanted():
            return b''
        if time.time() - state['updated_at'] >= 1.0:
            publishState(state)
        readable, unused_write, unused_error = select.select([fd], [], [], 1.0)
        if readable:
            pdu = os.read(fd, 64)
            if pdu:
                recordMessage('rx', pdu)
            return pdu


def attWrite(fd, opcode, handle, value):
    pdu = struct.pack('<BH', opcode, handle) + value
    recordMessage('tx', pdu)
    os.write(fd, pdu)


def decodeWeightFrame(frame):
    # Every weight frame, stable or not; the dashboard labels the raw flag and format bytes.
    if len(frame) != 18 or frame[0] != 0x10:
        return None
    if sum(frame[:-1]) & 0xFF != frame[-1]:
        return None
    raw = (frame[9] << 8) | frame[10]
    if frame[8] & 0x02:
        raw = -raw
    value = float(raw)
    if frame[11] & 0x40:
        value = raw/10
    unit = f'unit {frame[7]:02X}'
    if frame[7] in UNIT_NAMES:
        unit = UNIT_NAMES[frame[7]]
    timeout_seconds = ((frame[13] << 8) | frame[14])/2
    return {'value': value, 'unit': unit, 'flags': frame[8], 'format': frame[11], 'timeout_seconds': timeout_seconds}


# Weight frame flag bits with a known meaning (tare, negative, stable, under 1 kg) and the tenths
# format bit; the rest are unexplained.
KNOWN_FLAG_BITS = 0x01 | 0x02 | 0x08 | 0x10
KNOWN_FORMAT_BITS = 0x40


def undecodedBytes(pdu):
    # What a PDU carries beyond the decoded weight: a weight frame without its weight, checksum and
    # known flag and format bits; any other PDU whole. A change in these may be the charging state.
    frame = pdu[3:]
    if pdu[0] != ATT_NOTIFY or len(frame) != 18 or frame[0] != 0x10:
        return pdu
    return frame[:8] + bytes([frame[8] & ~KNOWN_FLAG_BITS & 0xFF]) + bytes([frame[11] & ~KNOWN_FORMAT_BITS & 0xFF]) + frame[12:17]


def logUndecodedChange(last_undecoded, pdu):
    # Logs a PDU whenever its undecoded bytes differ from the last of its kind (opcode, and the
    # handle and message type for notifications), so a charger plugged in or out shows which byte flips.
    kind = pdu[:1] + (pdu[1:4] if pdu[0] == ATT_NOTIFY else b'')
    undecoded = undecodedBytes(pdu)
    if last_undecoded.get(kind) == undecoded:
        return
    last_undecoded[kind] = undecoded
    stamp = time.strftime('%H:%M:%S')
    print(f'{stamp} raw {pdu.hex(" ")}', flush=True)


def holdsPath(seconds):
    return f'{holds_dir}/holds-{time.strftime("%Y-%m-%d", time.localtime(seconds))}.csv'


def saveHold(hold):
    # A saved hold is closed: the next stable frame starts a new one, even at the same weight.
    if hold.get('closed'):
        return
    hold['closed'] = True
    path = holdsPath(hold['start'])
    os.makedirs(holds_dir, exist_ok=True)
    new_file = not os.access(path, os.F_OK)
    handle = open(path, 'a', newline='')
    writer = csv.writer(handle, lineterminator='\n')
    if new_file:
        writer.writerow(HOLD_COLUMNS)
    writer.writerow([water.isoTime(hold['start']), water.isoTime(hold['end']), f'{hold["mean"]:.2f}', f'{hold["sd"]:.2f}',
                     hold['n'], hold.get('sip_ml', ''), hold.get('sip_id', '')])
    handle.close()


def addToHold(history, now, grams, step):
    # Stable frames within one display step of a hold's mean belong to it: a weight between two
    # steps flickers between them, and the hold averages that out. Frames arrive at a steady rate
    # (about 4 per second), so the frame mean is the time average. m2 is Welford's running sum of
    # squared deviations.
    if history and not history[-1].get('closed'):
        hold = history[-1]
        if abs(grams - hold['mean']) <= step:
            hold['n'] += 1
            delta = grams - hold['mean']
            hold['mean'] += delta/hold['n']
            hold['m2'] += delta*(grams - hold['mean'])
            hold['sd'] = math.sqrt(hold['m2']/(hold['n'] - 1))
            hold['end'] = now
            return hold
        saveHold(hold)
    hold = {'start': now, 'end': now, 'mean': grams, 'sd': 0.0, 'n': 1, 'm2': 0.0}
    history.append(hold)
    del history[:-HISTORY_LENGTH]
    return hold


def readScale(fd, state, sip_tracker):
    attWrite(fd, ATT_WRITE_REQ, CCCD_HANDLE, b'\x01\x00')
    readPdu(fd, state)  # write response (0x13)
    attWrite(fd, ATT_WRITE_REQ, AE02_CCCD_HANDLE, b'\x01\x00')
    timeout_seconds = readSettings()['timeout_seconds']
    attWrite(fd, ATT_WRITE_CMD, WRITE_HANDLE, timeoutCommand(timeout_seconds))
    sent_at = time.monotonic()
    state['timeout_sent_at'] = time.time()
    state['keep_alive_paused'] = False
    attWrite(fd, ATT_READ_REQ, BATTERY_LEVEL_HANDLE, b'')
    battery_read_at = time.monotonic()
    state['connected'] = True
    state['error'] = ''
    publishState(state)

    last_grams = None
    last_undecoded = {}
    water.connectionStarted(sip_tracker)
    while True:
        pdu = readPdu(fd, state)
        if len(pdu) == 0:
            break
        logUndecodedChange(last_undecoded, pdu)
        # The app only sends this on connect; resending mid-connection lets the dashboard change it live.
        settings = readSettings()
        if settings['timeout_seconds'] != timeout_seconds:
            timeout_seconds = settings['timeout_seconds']
            attWrite(fd, ATT_WRITE_CMD, WRITE_HANDLE, timeoutCommand(timeout_seconds))
            sent_at = time.monotonic()
            state['timeout_sent_at'] = time.time()
            print(f'auto-off set to {timeout_seconds} s', flush=True)
        keep_alive = settings['keep_alive'] and not state['keep_alive_paused']
        if keep_alive and time.monotonic() - sent_at >= KEEP_ALIVE_SECONDS:
            attWrite(fd, ATT_WRITE_CMD, WRITE_HANDLE, timeoutCommand(timeout_seconds))
            sent_at = time.monotonic()
            state['timeout_sent_at'] = time.time()
        if time.monotonic() - battery_read_at >= BATTERY_SECONDS:
            attWrite(fd, ATT_READ_REQ, BATTERY_LEVEL_HANDLE, b'')
            battery_read_at = time.monotonic()
        # The only read the logger sends is the battery level's.
        if pdu[0] == ATT_READ_RSP and len(pdu) >= 2:
            if state['battery_percent'] != pdu[1]:
                print(f'battery {pdu[1]}%', flush=True)
            state['battery_percent'] = pdu[1]
            state['battery_time'] = time.time()
            if pdu[1] < LOW_BATTERY_PERCENT and not state['keep_alive_paused']:
                state['keep_alive_paused'] = True
                if settings['keep_alive']:
                    print(f'battery below {LOW_BATTERY_PERCENT}%: keep-alive paused, scale turns itself off within {timeout_seconds} s', flush=True)
            publishState(state)
            continue
        if pdu[0] != ATT_NOTIFY:
            continue
        handle = pdu[1] | (pdu[2] << 8)
        if handle != NOTIFY_HANDLE:
            continue
        reading = decodeWeightFrame(pdu[3:])
        if reading == None:
            continue
        now = time.time()
        reading['time'] = now
        # Every frame, repeats included (about 4 per second), for the dashboard's live column.
        state['live_values'].append(reading)
        del state['live_values'][:-LIVE_LENGTH]
        # The big readout and the history of holds stay on stable gram readings.
        hold = None
        if reading['unit'] == 'g' and reading['flags'] & 0x08:
            grams = reading['value']
            if grams != last_grams:
                stamp = time.strftime('%H:%M:%S', time.localtime(now))
                print(f'{stamp},{grams}', flush=True)
                last_grams = grams
            # Grams come in 0.5 g steps while shown in tenths (under 1 kg), whole grams above.
            step = 0.5 if reading['format'] & 0x40 else 1.0
            hold = addToHold(state['history'], now, grams, step)
            state['grams'] = hold['mean']
            state['grams_sd'] = hold['sd']
            state['hold_start'] = hold['start']
            state['sample_time'] = now
        if reading['unit'] == 'g':
            water.trackSips(sip_tracker, reading['value'], hold, now)
        publishState(state)


def stopOnSignal(number, frame):
    raise SystemExit(0)


def main():
    state = {'connected': False, 'held': False, 'grams': None, 'grams_sd': None, 'hold_start': None, 'sample_time': None,
             'battery_percent': None, 'battery_time': None, 'timeout_sent_at': None, 'keep_alive_paused': False,
             'error': '', 'history': [], 'live_values': [], 'messages': messages, 'frames': frames, 'sent': sent}
    # A cup lifted before a power-off or restart is still tracked when it comes back.
    sip_tracker = water.newTracker()
    # systemd stops the logger with SIGTERM; save the hold in progress so today's list keeps it.
    signal.signal(signal.SIGTERM, stopOnSignal)
    try:
        while True:
            state['connected'] = False
            state['held'] = not connectWanted()
            publishState(state)
            if state['held']:
                time.sleep(0.5)
                continue
            fd, error = openAtt(SCALE_ADDR, SCALE_ADDR_TYPE)
            if error == 0:
                error = waitConnected(fd, state)
            if error == 0:
                print('connected', flush=True)
                # The scale drops the link when it powers itself off; that is the normal way a session ends.
                try:
                    readScale(fd, state, sip_tracker)
                    print('disconnected', flush=True)
                except OSError as failure:
                    state['error'] = f'Disconnected: {failure.strerror}'
                    print(state['error'], flush=True)
                if state['history']:
                    saveHold(state['history'][-1])
            elif error == errno.ECANCELED:
                print('stopped connecting; released from the dashboard', flush=True)
            else:
                state['error'] = f'Connect failed: {os.strerror(error)}'
                print(state['error'], flush=True)
            os.close(fd)
            state['connected'] = False
            publishState(state)
            time.sleep(RETRY_SECONDS)
    finally:
        if state['history']:
            saveHold(state['history'][-1])


if __name__ == '__main__':
    main()
