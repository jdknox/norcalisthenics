#!/usr/bin/env python3
# Usage: cs10e_probe.py plain|fedcba|replay [SESSION_SECONDS [MEASUREMENTS]]
# Connects to the Arboleaf CS10E from the Pi and replays the Arboleaf app's FFF2 sequence
# (btsnoop 2026-12-11 12:03:36) to find out whether the AE01 handshake is required.
#   plain   only FFF1/FFF2, no AE00 service at all
#   fedcba  also subscribe to AE02 and send the plain fe dc ba info request on AE01
#   replay  also replay the app's encrypted AE01 packets from that capture
# Step on the scale after starting; it only advertises while awake.
import csv
import ctypes
import errno
import fcntl
import os
import select
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time

import arboreader

SCALE_ADDRESS = 'FF:07:00:15:C2:E0'
CONNECT_SECONDS = 180
FFF1_VALUE_HANDLE = 0x0012
FFF1_CCCD_HANDLE = 0x0013
FFF2_HANDLE = 0x0015
AE01_HANDLE = 0x0082
AE02_VALUE_HANDLE = 0x0084
AE02_CCCD_HANDLE = 0x0085
ATT_MTU = 512
QN_EPOCH = 946684800  # 2000-01-01 UTC; the app's time sync counts UTC seconds from here
# Sent by the app on AE01 on the second connection of the capture.
REPLAY_AE01 = [
    '0005eff700e9a13ae5ca0bcbd0484764bd',
    '0270617373',
    '01f85af422f90bd5025c735c61f8fd47fb',
]
FEDCBA_INFO_REQUEST = 'fedcbac003000613ffffffff00ef'
# Profile bytes copied from the app's A0 frames after the user id (00 03 E8 = 1000).
PROFILE_BODY = '002d07580702'
USER_ID_TEXT = os.environ.get('CS10E_USER_ID', '1000')  # a number, or 'fresh' for a new id per connection
ATT_REQUEST_OPCODES = {0x04, 0x06, 0x08, 0x0A, 0x0C, 0x0E, 0x10, 0x12, 0x16, 0x18, 0x20}
# ---------------------------------------------------------------------------
# CS10E impedance channels
#
# Order of the ten u16 LE values (tenths of an ohm) in each 0.1 ohm block:
#   index  0 LH20   1 LH100   left arm   (H = hand)
#   index  2 RH20   3 RH100   right arm
#   index  4 LF20   5 LF100   left leg   (F = foot)
#   index  6 RF20   7 RF100   right leg
#   index  8 T20    9 T100    torso
# Labels from ble-scale-sync issue #331. 20/100 kHz from the Euler CS10E and
# Yolanda CP10A specs; every segment reads 11-21% lower at 100 kHz, as expected.
#
# Where the blocks are:
#   B1 (119 bytes, live result)   weight 5-6, block 1 at 7, block 2 at 27
#   B4 (125 bytes, stored record) time 7-10, weight 11-12, block 1 at 13, block 2 at 33
# Block 2 is not a correction of block 1: within one connection it keeps the
# first measurement's values (T100 differed by 0.1 ohm), and after a reconnect
# it matches the new measurement again. Use block 1.
# B1 also ends with the same ten values at 0.01 ohm, each followed by 10 27
# (10000), in a different order: LH20 RH20 T20 LF20 RF20, then the five at
# 100 kHz. After a failed measurement that tail repeats the last good result.
#
# Measurement order: all five segments at 20 kHz (LH, RH, LF, RF, T), then all
# five at 100 kHz. A measurement that loses contact stops and zeroes the rest,
# shows no result on the display, but still sends the partial frame:
#   13:23:50  left hand too loose: 20 kHz pass done, every 100 kHz value zero;
#             LH20 129.6 and LF20 100.8 (vs ~283 and ~250), so the values sent
#             before the abort are wrong too
#   13:16:36  paper under right thumb: LH20 only, so it failed at RH20
# Treat any zero in block 1 as a failed measurement; it is logged with a note.
# Full contact (bare feet, both handles) is required; right hand only gave all
# zeros twice (13:01, 13:02).
#
# Left/right confirmed 2026-12-11 by a loose-grip test (20 kHz, ohms):
#   grip           LH     RH     LF     RF     T
#   left loose     269.2  275.3  253.2  244.9  30.1
#   right loose    285.4  264.0  248.9  246.8  26.8
#   both firm      283.2  277.0  250.0  244.7  24.0
# Only the loose side's arm value moved (down 13-14 ohm; the other arm stayed
# within 2 ohm) and the torso rose 3-6 ohm. The segments are computed from
# electrode-pair paths, so poor contact shifts impedance from that arm into
# the torso. Wetting a hand or foot barely changed anything (separate current
# and voltage electrodes cancel skin contact).
#
# Electrodes (2026-12-11): each handle has a thumb electrode and a finger
# plate, each foot plate a heel and a toe electrode.
#   thumbs, toes   current. A left thumb too loose to pass full current halved
#                  both LH and LF, so the left-arm and left-leg measurements
#                  both drive current through the left thumb.
#   finger plates  voltage sense. Thumbs only (no fingers) aborts.
#   left heel      blocking it aborts before any value, every time (3 tries).
#                  Probably a shared voltage reference the contact check needs.
#   right heel     blocking it never aborts (3 tries): RF20 530-560 ohm (~2.1x
#                  LF20) and T20 12-16 ohm, the rest normal. The contact check
#                  doesn't cover it, so RF20/LF20 > 1.3 gets a note in the CSV.
# Timing after the stable weight: a full measurement takes ~13.4 s; a contact
# failure aborts after 4-5 s, apparently in a contact check before measuring.
# The single LH20 value in the right-thumb and right-toe aborts came from that
# check, so the abort point doesn't map electrodes to segments reliably. The
# left-hand-too-loose case ran the full 13.4 s and lost only the 100 kHz pass.
# Data: data/arboleaf/cs10e-2026-12-11-131045.csv, -132301.csv, -133836.csv
# ---------------------------------------------------------------------------
CHANNEL_NAMES = ['LH20', 'LH100', 'RH20', 'RH100', 'LF20', 'LF100', 'RF20', 'RF100', 'T20', 'T100']
# Normal RF20/LF20 was 0.97-0.99 on 2026-12-11; a blocked right heel gave 2.04-2.13.
RIGHT_HEEL_SUSPECT_RATIO = 1.3
# The scale's weight memory snaps both the stable weight and the last live frames to a remembered
# value. The A2 frame tells the scale a previous weight (the app sent 77.85 kg); test whether
# sending 0 clears the memory. Set CS10E_LAST_WEIGHT_KG to change it.
LAST_WEIGHT_KG = float(os.environ.get('CS10E_LAST_WEIGHT_KG', '77.85'))
# Settling frames further than this from the stable weight are the step-on ramp or step-off.
SETTLING_WINDOW_KG = 1.0
weights_path = os.path.expanduser(time.strftime('~/.local/share/norcalisthenics/arboleaf/cs10e-%Y-%m-%d-%H%M%S-weights.csv'))
settling_weights = []
# Byte 3 of the 13 config frame is the unit (1 kg, 2 lb). CS10E_ALTERNATE_UNITS=1 switches
# between lb and kg on every connection, to test whether a unit change clears the weight memory.
UNIT_KG = 0x01
UNIT_LB = 0x02
ALTERNATE_UNITS = os.environ.get('CS10E_ALTERNATE_UNITS') == '1'
connection_count = 0
unit_code = UNIT_KG
recorded_count = 0
measurement_limit = None  # stop the session after this many saved measurements; None = no limit


def withChecksum(hex_text):
    body = bytes.fromhex(hex_text)
    return body + bytes([sum(body) & 0xFF])


def clock():
    now = time.time()
    return time.strftime('%H:%M:%S', time.localtime(now)) + f'.{int(now*1000) % 1000:03d}'


def readOhms(value, offset):
    # Ten u16 LE values in tenths of an ohm, in CHANNEL_NAMES order.
    ohms = []
    for index in range(10):
        start = offset + index*2
        ohms.append(int.from_bytes(value[start:start + 2], 'little')/10)
    return ohms


def limitReached():
    return measurement_limit != None and recorded_count >= measurement_limit


# cs10e_context.sh writes the current context (morning, pre-workout, post-workout, rest-day, ...)
# here; it tags the measurements recorded within CONTEXT_SECONDS of being set.
context_path = os.path.expanduser('~/.local/share/norcalisthenics/arboleaf/cs10e-context.txt')
CONTEXT_SECONDS = 2*3600


# One row per step-on, in the bia directory beside the Etekcity's CSVs. The first four columns are
# the Etekcity's format, so the protein site reads and backs up CS10E weigh-ins the same way; its
# impedance_ohms stays empty because the ten segment values after it are not comparable with the
# Etekcity's single foot-to-foot value. source says where the row came from:
#   B1    live weigh-in, completed by the measurement the scale sent right after it
#   none  live weigh-in the scale sent no measurement for (stepped off, or the link dropped)
#   B4    measurement the scale stored while not connected; its time is the scale's clock
# A measurement with zeros lost contact. It stays in the log with a note; the site flags it.
STEP_ON_PATH = os.path.expanduser('~/.local/share/norcalisthenics/bia/cs10e_step_ons.csv')
STEP_ON_HEADER = ['unix_timestamp', 'iso8601_timestamp', 'weight_kg', 'impedance_ohms', 'source'] + CHANNEL_NAMES + ['context', 'notes', 'raw']
# B1 arrives 1-15 s after the stable weight; until then the weigh-in waits here.
pending_weigh_in = None
# The scale resends stored records, sometimes with a slightly different time; identical impedances
# mean the same measurement. Loaded from the log on the first B4.
logged_ohms = None


def readStepOns(path, first_date=''):
    # The step-ons on first_date (YYYY-MM-DD) or later, oldest first. ohms is None when the scale
    # sent no measurement.
    step_ons = []
    if not os.access(path, os.F_OK):
        return step_ons
    handle = open(path, newline='')
    for row in csv.DictReader(handle):
        if row['iso8601_timestamp'][:10] < first_date:
            continue
        try:
            ohms = [float(row[channel]) for channel in CHANNEL_NAMES]
        except ValueError:
            ohms = None
        step_ons.append({'unix_timestamp': row['unix_timestamp'], 'timestamp': row['iso8601_timestamp'],
                         'weight_text': row['weight_kg'], 'weight_kg': float(row['weight_kg']), 'source': row['source'],
                         'ohms': ohms, 'context': row['context'], 'notes': row['notes']})
    handle.close()
    return sorted(step_ons, key=lambda step_on: int(step_on['unix_timestamp']))


def contextAt(seconds):
    # The context applies from when it was set until CONTEXT_SECONDS later, so a stored record
    # from before then stays untagged.
    try:
        set_at = os.path.getmtime(context_path)
        if not set_at <= seconds <= set_at + CONTEXT_SECONDS:
            return ''
        handle = open(context_path)
        text = handle.read().strip()
        handle.close()
    except OSError:
        return ''
    return text.replace(',', ';').replace('\n', ' ')


def currentContext():
    return contextAt(time.time())


def isoTime(seconds):
    offset = time.strftime('%z', time.localtime(seconds))
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(seconds)) + offset[:3] + ':' + offset[3:]


def writeStepOn(seconds, kilograms, source, ohms, context, notes, raw):
    new_file = not os.access(STEP_ON_PATH, os.F_OK)
    handle = open(STEP_ON_PATH, 'a', newline='')
    writer = csv.writer(handle, lineterminator='\n')
    if new_file:
        writer.writerow(STEP_ON_HEADER)
    ohms_cells = [f'{value:.1f}' for value in ohms] if ohms else ['']*len(CHANNEL_NAMES)
    writer.writerow([seconds, isoTime(seconds), f'{kilograms:.3f}', '', source] + ohms_cells + [context, notes, raw])
    handle.close()
    print(f'{clock()} step-on {isoTime(seconds)} {kilograms:.2f} kg {source} [{context}] {notes}', flush=True)


def writePendingWeighIn():
    # A weigh-in the scale sent no measurement for still counts as a step-on.
    global pending_weigh_in
    if pending_weigh_in == None:
        return
    writeStepOn(pending_weigh_in['seconds'], pending_weigh_in['kilograms'], 'none', None, pending_weigh_in['context'], 'no measurement', '')
    pending_weigh_in = None


def measurementNotes(measured_ohms):
    # Any zero means the scale aborted (it shows no result); the values it did send are unreliable.
    if not all(measured_ohms):
        return ['incomplete measurement: check contact']
    # The contact check misses a poor right-heel contact: RF reads ~2x and T drops instead of aborting.
    right_leg_ratio = measured_ohms[6]/measured_ohms[4]
    if right_leg_ratio > RIGHT_HEEL_SUSPECT_RATIO:
        return [f'RF20/LF20 {right_leg_ratio:.2f}: check right heel contact']
    return []


def recordMeasurement(source, value, record_seconds, kilograms, measured_ohms):
    global recorded_count, pending_weigh_in, logged_ohms
    pairs = ' '.join(f'{name}={ohms:.1f}' for name, ohms in zip(CHANNEL_NAMES, measured_ohms))
    print(f'{clock()} {source} {kilograms:.2f} kg at {isoTime(record_seconds)}: {pairs}', flush=True)
    if logged_ohms == None:
        logged_ohms = {tuple(step_on['ohms']) for step_on in readStepOns(STEP_ON_PATH) if step_on['ohms']}
    if source == 'B4' and tuple(measured_ohms) in logged_ohms:
        print(f'{clock()} B4 already logged', flush=True)
        return
    notes = measurementNotes(measured_ohms)
    if source == 'B1' and pending_weigh_in != None:
        # The row keeps the weigh-in's time and stable weight, which name the reading on the site.
        weigh_in = pending_weigh_in
        pending_weigh_in = None
        if abs(kilograms - weigh_in['kilograms']) > 0.05:
            notes.append(f'measured at {kilograms:.2f} kg')
        writeStepOn(weigh_in['seconds'], weigh_in['kilograms'], source, measured_ohms, weigh_in['context'], '; '.join(notes), value.hex())
    else:
        if source == 'B1':
            notes.append('no stable weight logged')
        writeStepOn(record_seconds, kilograms, source, measured_ohms, contextAt(record_seconds), '; '.join(notes), value.hex())
    logged_ohms.add(tuple(measured_ohms))
    recorded_count += 1


def describe(value):
    if len(value) == 20 and value[0] == 0x10:
        kilograms = ((value[5] << 8) | value[6])/100
        stable = 'stable' if value[3] == 0x01 else 'settling'
        return f'  weight {kilograms:.2f} kg {stable}'
    if value[0] == 0x23:
        return '  (0x23)'
    if value[0] == 0xB1:
        return '  measurement (B1)'
    if value[0] == 0xB4:
        return '  stored record (B4)'
    return ''


def noteWeightFrame(value):
    # Collects live weights until the stable frame, then logs the stable weight beside the
    # median and SD of the settling weights near it, and how many of the last settling frames
    # already equaled the stable value (the memory snapping in).
    # Always kg in hundredths: the config frame's unit only changes the display (unit test,
    # 2026-12-11 14:52).
    global settling_weights, pending_weigh_in
    kilograms = ((value[5] << 8) | value[6])/100
    if value[3] != 0x01:
        settling_weights.append(kilograms)
        return
    if not settling_weights:
        return
    near = [settling for settling in settling_weights if abs(settling - kilograms) <= SETTLING_WINDOW_KG]
    trailing_equal = 0
    for settling in reversed(settling_weights):
        if settling != kilograms:
            break
        trailing_equal += 1
    settling_weights = []
    if not near:
        return
    median = statistics.median(near)
    deviation = statistics.stdev(near) if len(near) > 1 else 0.0
    print(f'{clock()} stable {kilograms:.2f} kg, settling median {median:.3f} sd {deviation:.3f} n {len(near)}, last {trailing_equal} equal to stable', flush=True)
    new_file = not os.access(weights_path, os.F_OK)
    handle = open(weights_path, 'a')
    if new_file:
        handle.write('received,display_unit,last_weight_sent_kg,stable_kg,settling_median_kg,settling_sd_kg,settling_n,trailing_equal_n,settling_weights\n')
    received = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    weights_text = ' '.join(f'{settling:.2f}' for settling in near)
    unit_name = 'kg' if unit_code == UNIT_KG else 'lb'
    handle.write(f'{received},{unit_name},{LAST_WEIGHT_KG:.2f},{kilograms:.2f},{median:.3f},{deviation:.3f},{len(near)},{trailing_equal},{weights_text}\n')
    handle.close()
    writePendingWeighIn()
    pending_weigh_in = {'seconds': int(time.time()), 'kilograms': kilograms, 'context': currentContext()}


def decodeMeasurement(value):
    if len(value) == 20 and value[0] == 0x10:
        noteWeightFrame(value)
    # B1: weight at 5-6, measured ohms at 7 (weigh-in just done, no timestamp).
    # B4: record time at 7-10, weight at 11-12, measured ohms at 13.
    if value[0] == 0xB1 and len(value) == 0x77:
        kilograms = int.from_bytes(value[5:7], 'little')/100
        recordMeasurement('B1', value, int(time.time()), kilograms, readOhms(value, 7))
    if value[0] == 0xB4 and len(value) == 0x7D:
        seconds = int.from_bytes(value[7:11], 'little') + QN_EPOCH
        kilograms = int.from_bytes(value[11:13], 'little')/100
        recordMeasurement('B4', value, seconds, kilograms, readOhms(value, 13))


SCAN_SECONDS = 10
SCAN_COMMANDS = b'menu scan\ntransport le\nduplicate-data on\nback\nscan on\n'


def waitAdvertising(deadline):
    # Connect only to a scale that is advertising right now. On the Pi's 6.1.21 kernel a pending
    # L2CAP connect that times out or is refused can oops in l2cap_chan_timeout and hang the Pi
    # (2026-12-25 00:39:47), and the scale sleeps most of the time.
    # Plain 'scan on' interleaves about 10 s of LE scanning with 5 s of BR/EDR inquiry, so the
    # discovery filter is set to LE only. Only an RSSI line counts: bluetoothctl also prints the
    # address when BlueZ drops a device it has stopped seeing ([DEL]), and a connect after that
    # one failed (2026-12-25 00:53:56, Renpho tape).
    address = SCALE_ADDRESS.encode('ascii')
    while time.monotonic() < deadline:
        scan = subprocess.Popen(['bluetoothctl'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.write(scan.stdin.fileno(), SCAN_COMMANDS)
        session_end = min(deadline, time.monotonic() + SCAN_SECONDS)
        output = b''
        found = False
        while not found:
            remaining = session_end - time.monotonic()
            if remaining <= 0:
                break
            readable, unused_write, unused_error = select.select([scan.stdout], [], [], remaining)
            if not readable:
                break
            chunk = os.read(scan.stdout.fileno(), 4096)
            if len(chunk) == 0:
                break
            output = output + chunk
            lines = output.split(b'\n')
            output = lines[-1]
            for line in lines[:-1]:
                if address in line and b'RSSI' in line:
                    found = True
        scan.terminate()
        scan.wait()
        if found:
            print(f'{clock()} advertising', flush=True)
            return True
    return False


def connect(deadline):
    busy_count = 0
    while time.monotonic() < deadline:
        if not waitAdvertising(deadline):
            return None
        fd, connect_error = arboreader.openAtt(SCALE_ADDRESS, arboreader.BDADDR_LE_PUBLIC)
        if connect_error == 0:
            unused_read, writable, failed = select.select([], [fd], [fd], deadline - time.monotonic())
            if writable or failed:
                value = ctypes.c_int(0)
                size = ctypes.c_uint32(ctypes.sizeof(value))
                arboreader.check(arboreader.libc.getsockopt(fd, arboreader.SOL_SOCKET, arboreader.SO_ERROR, ctypes.byref(value), ctypes.byref(size)), 'getsockopt')
                connect_error = value.value
            else:
                connect_error = errno.ETIMEDOUT
        if connect_error == 0:
            return fd
        print(f'{clock()} connect failed: {os.strerror(connect_error)}', flush=True)
        os.close(fd)
        busy_count = busy_count + 1 if connect_error == errno.EBUSY else 0
        if busy_count >= BUSY_DROP_COUNT:
            dropLeftoverLink()
            busy_count = 0
        time.sleep(1)
    return None


# A connect that times out can still complete in the controller after the socket is closed
# (2026-12-19 11:24:05). The controller then holds a link to the scale that no socket owns, and
# every connect fails with EBUSY. connect() runs only while this logger has no socket to the
# scale, so a link to the scale found here is not carrying a reading and is safe to drop.
BUSY_DROP_COUNT = 5
HCIGETCONNLIST = 0x800448D4  # _IOR('H', 212, int)
HCI_CONN_INFO_SIZE = 16  # handle u16, bdaddr 6, type u8, out u8, state u16, link_mode u32
HCI_MAX_CONNECTIONS = 10
BT_CONNECTED = 1  # a pending connect is state 5 with handle 0xFFFF
HCI_DISCONNECT = 0x0406
HCI_REMOTE_USER_TERMINATED = 0x13


def sendHciCommand(opcode, parameters):
    packet = struct.pack('<BHB', 0x01, opcode, len(parameters)) + parameters
    hci = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    try:
        hci.bind((0,))
        hci.send(packet)
    finally:
        hci.close()


def scaleLinkHandle():
    address = bytes.fromhex(SCALE_ADDRESS.replace(':', ''))[::-1]
    request = bytearray(struct.pack('<HH', 0, HCI_MAX_CONNECTIONS) + bytes(HCI_CONN_INFO_SIZE*HCI_MAX_CONNECTIONS))
    hci = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    try:
        fcntl.ioctl(hci.fileno(), HCIGETCONNLIST, request)
    finally:
        hci.close()
    count = struct.unpack_from('<H', request, 2)[0]
    for index in range(count):
        offset = 4 + index*HCI_CONN_INFO_SIZE
        state = struct.unpack_from('<H', request, offset + 10)[0]
        if bytes(request[offset + 2:offset + 8]) == address and state == BT_CONNECTED:
            return struct.unpack_from('<H', request, offset)[0]
    return None


def dropLeftoverLink():
    try:
        handle = scaleLinkHandle()
        if handle == None:
            print(f'{clock()} connect busy, but no leftover link to the scale', flush=True)
            return
        sendHciCommand(HCI_DISCONNECT, struct.pack('<HB', handle, HCI_REMOTE_USER_TERMINATED))
        print(f'{clock()} tx HCI disconnect of leftover link, handle {handle:#x}', flush=True)
    except OSError as error:
        print(f'{clock()} dropping leftover link failed: {error}', flush=True)


# About 4 s after connecting the scale asks (L2CAP connection parameter update) for a 15-35 ms
# interval and a 3 s supervision timeout. Through a wall at -89 dBm it loses more than 3 s of
# packets around the impedance phase and the link drops (btmon, 2026-12-11 20:05). As central, the
# Pi then sets the same interval with a 10 s timeout. Sending HCI commands needs CAP_NET_RAW,
# which pi_cs10e_logger.service grants.
SOL_L2CAP = 6
L2CAP_CONNINFO = 0x02
HCI_LE_CONNECTION_UPDATE = 0x2013
CONNECTION_UPDATE_DELAY_SECONDS = 6.0
SUPERVISION_TIMEOUT_10MS = 1000


def connectionHandle(fd):
    info = ctypes.create_string_buffer(8)
    size = ctypes.c_uint32(len(info))
    arboreader.check(arboreader.libc.getsockopt(fd, SOL_L2CAP, L2CAP_CONNINFO, info, ctypes.byref(size)), 'getsockopt L2CAP_CONNINFO')
    return struct.unpack('<H', info.raw[:2])[0]


def lengthenSupervisionTimeout(handle):
    # Interval 12-28 x 1.25 ms, latency 0, timeout x 10 ms, connection event length 0.
    parameters = struct.pack('<HHHHHHH', handle, 12, 28, 0, SUPERVISION_TIMEOUT_10MS, 0, 0)
    try:
        sendHciCommand(HCI_LE_CONNECTION_UPDATE, parameters)
        print(f'{clock()} tx LE connection update, handle {handle:#x}, supervision timeout {SUPERVISION_TIMEOUT_10MS*10} ms', flush=True)
    except OSError as error:
        print(f'{clock()} LE connection update failed: {error}', flush=True)


def send(fd, pdu, label):
    print(f'{clock()} tx {label} {pdu.hex(" ")}', flush=True)
    os.write(fd, pdu)


def pump(fd, seconds, wanted_first_byte=None):
    # Prints everything the scale sends, answers its ATT requests, and returns the first FFF1
    # notification that starts with wanted_first_byte (None waits the full time).
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        readable, unused_write, unused_failed = select.select([fd], [], [], remaining)
        if not readable:
            return None
        pdu = os.read(fd, ATT_MTU + 16)
        if not pdu:
            raise ConnectionError('scale closed the connection')
        opcode = pdu[0]
        if opcode == 0x02:
            print(f'{clock()} rx MTU request {int.from_bytes(pdu[1:3], "little")}', flush=True)
            send(fd, bytes([0x03]) + ATT_MTU.to_bytes(2, 'little'), 'MTU response')
            continue
        if opcode in (0x1B, 0x1D):
            handle = int.from_bytes(pdu[1:3], 'little')
            value = pdu[3:]
            name = {FFF1_VALUE_HANDLE: 'FFF1', AE02_VALUE_HANDLE: 'AE02'}.get(handle, f'{handle:#06x}')
            print(f'{clock()} rx {name} {value.hex(" ")}{describe(value)}', flush=True)
            if opcode == 0x1D:
                os.write(fd, bytes([0x1E]))
            if handle == FFF1_VALUE_HANDLE and value:
                decodeMeasurement(value)
                # A new user id only takes effect on a new connection, so start one per weigh-in.
                if USER_ID_TEXT == 'fresh' and value[0] == 0xB1:
                    raise ConnectionError('result received; reconnecting as a new user')
                if limitReached():
                    return None
            # The app acknowledges each stored record; without this the scale resends it.
            if handle == FFF1_VALUE_HANDLE and value and value[0] == 0xB4:
                writeCommand(fd, FFF2_HANDLE, withChecksum('b50401'), 'B4 ack')
            if handle == FFF1_VALUE_HANDLE and value and value[0] == wanted_first_byte:
                return value
            continue
        if opcode in ATT_REQUEST_OPCODES:
            print(f'{clock()} rx request {pdu.hex(" ")}, answering not supported', flush=True)
            os.write(fd, bytes([0x01, opcode, 0x00, 0x00, 0x06]))
            continue
        print(f'{clock()} rx ATT {pdu.hex(" ")}', flush=True)


def writeCommand(fd, handle, value, label):
    send(fd, bytes([0x52]) + handle.to_bytes(2, 'little') + value, label)


def subscribe(fd, cccd_handle, label):
    send(fd, bytes([0x12]) + cccd_handle.to_bytes(2, 'little') + b'\x01\x00', label)
    pump(fd, 1.0)


def handshake(fd, mode):
    subscribe(fd, FFF1_CCCD_HANDLE, 'subscribe FFF1')
    if mode != 'plain':
        subscribe(fd, AE02_CCCD_HANDLE, 'subscribe AE02')
    pump(fd, 2.0, 0x12)
    if mode == 'replay':
        for packet in REPLAY_AE01:
            writeCommand(fd, AE01_HANDLE, bytes.fromhex(packet), 'AE01')
            pump(fd, 0.3)
    if mode != 'plain':
        writeCommand(fd, AE01_HANDLE, bytes.fromhex(FEDCBA_INFO_REQUEST), 'AE01 info')
        pump(fd, 0.5)

    global connection_count, unit_code
    connection_count += 1
    unit_code = UNIT_LB if ALTERNATE_UNITS and connection_count % 2 == 1 else UNIT_KG
    writeCommand(fd, FFF2_HANDLE, withChecksum(f'130aff{unit_code:02x}1000000200'), f'config unit {unit_code}')
    pump(fd, 2.0, 0x14)
    qn_seconds = int(time.time()) - QN_EPOCH
    writeCommand(fd, FFF2_HANDLE, withChecksum('2009ff' + qn_seconds.to_bytes(4, 'little').hex() + '98'), 'time')
    pump(fd, 2.0, 0x21)
    # A0 04 FE is the app's deleteUser (index FE). It clears the users registered on earlier
    # connections; without it, every A0 01 below takes a new slot until all 8 are full, and then
    # the scale dropped the link mid-measurement (2026-12-11 19:39-19:42). Fresh mode skips it
    # to test whether the weight memory follows the user.
    if USER_ID_TEXT != 'fresh':
        writeCommand(fd, FFF2_HANDLE, withChecksum('a00d04fe' + '00'*8), 'A0 04 delete users')
        pump(fd, 2.0, 0xA1)
    # A0 01 [slot 00 = new] [user id u16 BE] [profile] registers a user; the A1 reply's byte 3 is
    # the slot the scale assigned. A0 02 [slot] [user id] [profile] then selects that user.
    # The weight memory may be per user, so CS10E_USER_ID=fresh registers a new id each connection.
    user_id = int(time.time()) % 60000 + 2000 if USER_ID_TEXT == 'fresh' else int(USER_ID_TEXT)
    user_hex = user_id.to_bytes(2, 'big').hex()
    writeCommand(fd, FFF2_HANDLE, withChecksum('a00d0100' + user_hex + PROFILE_BODY), f'A0 01 register user {user_id}')
    reply = pump(fd, 2.0, 0xA1)
    slot = reply[3] if reply != None and len(reply) > 3 else 0x02
    print(f'{clock()} user {user_id} got slot {slot}', flush=True)
    writeCommand(fd, FFF2_HANDLE, withChecksum('2206ff0005'), 'stored-data query')
    writeCommand(fd, FFF2_HANDLE, withChecksum(f'a00d02{slot:02x}' + user_hex + PROFILE_BODY), f'A0 02 select slot {slot}')
    pump(fd, 2.0, 0xA1)
    last_weight = round(LAST_WEIGHT_KG*100).to_bytes(2, 'big').hex()
    writeCommand(fd, FFF2_HANDLE, withChecksum('a20602' + last_weight), 'A2 last weight')


def main():
    global measurement_limit
    if len(sys.argv) not in (2, 3, 4) or sys.argv[1] not in ('plain', 'fedcba', 'replay'):
        sys.exit('Usage: cs10e_probe.py plain|fedcba|replay [SESSION_SECONDS [MEASUREMENTS]]')
    mode = sys.argv[1]
    session_seconds = float(sys.argv[2]) if len(sys.argv) >= 3 else 60
    if len(sys.argv) == 4:
        measurement_limit = int(sys.argv[3])
    # Stays connected for the whole session and reconnects if the scale drops the link.
    session_end = time.monotonic() + session_seconds
    print(f'{clock()} mode {mode}; waiting for {SCALE_ADDRESS}, step on the scale', flush=True)
    print(f'{clock()} recording step-ons to {STEP_ON_PATH}', flush=True)
    while time.monotonic() < session_end and not limitReached():
        fd = connect(min(session_end, time.monotonic() + CONNECT_SECONDS))
        if fd == None:
            continue
        print(f'{clock()} connected', flush=True)
        update_timer = None
        try:
            update_timer = threading.Timer(CONNECTION_UPDATE_DELAY_SECONDS, lengthenSupervisionTimeout, (connectionHandle(fd),))
            update_timer.daemon = True
            update_timer.start()
            handshake(fd, mode)
            print(f'{clock()} handshake sent; listening until the session ends', flush=True)
            pump(fd, session_end - time.monotonic())
        except (ConnectionError, OSError) as error:
            print(f'{clock()} disconnected: {error}', flush=True)
        if update_timer != None:
            update_timer.cancel()
        os.close(fd)
        # A measurement cut off by the disconnect comes back later as a stored B4 record of its own.
        writePendingWeighIn()
    print(f'{clock()} session over, {recorded_count} measurements saved', flush=True)


if __name__ == '__main__':
    main()
