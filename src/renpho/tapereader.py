import ctypes
import os
import select
import struct
import subprocess
import sys
import time

# Linux only. Reads the Renpho R-MTX01 body tape over an L2CAP ATT socket, like arboleaf/arboreader.py.
# The tape takes no commands and powers itself off 20 s after the last tape movement or button press
# (the Renpho app is cut off at 20 s too), so the reader just reconnects whenever the tape wakes.
#
# Frame (20 ASCII bytes per notification): *LLLLL;BBBBB;CCCCXY\n
#   LLLLL  length in 0.1 mm, always metric (1 mm steps)
#   BBBBB  unknown, zero so far
#   CCCC   unknown on this tape; other Renpho tapes put circumference mode in the last digit
#   X      P live, S check-mark button pressed (comes as a burst of identical frames)
#   Y      M or I, the display unit chosen with the power button; does not change LLLLL
# While reading 0 the tape also sends all-zero 20-byte frames, which are skipped.

AF_BLUETOOTH = 31
SOCK_SEQPACKET = 5
BTPROTO_L2CAP = 0
ATT_CID = 4
BDADDR_LE_PUBLIC = 1

TAPE_ADDR = 'C0:60:52:01:2D:E6'
# Handles from gatttool --characteristics on the Pi, 2026-12-24.
NOTIFY_HANDLE = 0x000B
CCCD_HANDLE = 0x000C

ATT_EXCHANGE_MTU_REQ = 0x02
ATT_EXCHANGE_MTU_RSP = 0x03
ATT_DEFAULT_MTU = 23
ATT_WRITE_REQ = 0x12
ATT_WRITE_RSP = 0x13
ATT_NOTIFY = 0x1B

FRAME_LENGTH = 20
RETRY_SECONDS = 1
SCAN_SECONDS = 10
SCAN_COMMANDS = b'menu scan\ntransport le\nduplicate-data on\nback\nscan on\n'
SAVES_PATH = os.path.expanduser('~/.local/share/norcalisthenics/renpho/tape-saves.csv')

libc = ctypes.CDLL(None, use_errno=True)


def sockaddrL2(addr_text, addr_type):
    addr_bytes = bytes(reversed(bytes.fromhex(addr_text.replace(':', ''))))
    return struct.pack('<HH6sHBx', AF_BLUETOOTH, 0, addr_bytes, ATT_CID, addr_type)


def check(result, what):
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, f'{what}: {os.strerror(error)}')
    return result


def waitAdvertising(addr_text):
    # Connect only to a tape that is advertising right now. On the Pi's 6.1.21 kernel a pending
    # L2CAP connect that times out or is refused can oops in l2cap_chan_timeout and hang the Pi
    # (2026-12-25 00:39:47), and the tape sleeps most of the time.
    # Plain 'scan on' interleaves about 10 s of LE scanning with 5 s of BR/EDR inquiry, which made
    # a wake take 10-15 s to notice, so the discovery filter is set to LE only. Only an RSSI line
    # counts: bluetoothctl also prints the address when BlueZ drops a device it has stopped seeing
    # ([DEL]), and a connect after that one failed (2026-12-25 00:53:56).
    address = addr_text.encode('ascii')
    while True:
        scan = subprocess.Popen(['bluetoothctl'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.write(scan.stdin.fileno(), SCAN_COMMANDS)
        session_end = time.monotonic() + SCAN_SECONDS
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
            print(f'{stamp(time.time())} advertising', flush=True)
            return


def openAtt(addr_text):
    fd = check(libc.socket(AF_BLUETOOTH, SOCK_SEQPACKET, BTPROTO_L2CAP), 'socket')
    local = sockaddrL2('00:00:00:00:00:00', BDADDR_LE_PUBLIC)
    check(libc.bind(fd, local, len(local)), 'bind')
    remote = sockaddrL2(addr_text, BDADDR_LE_PUBLIC)
    connect_error = 0
    if libc.connect(fd, remote, len(remote)) < 0:
        connect_error = ctypes.get_errno()
    return fd, connect_error


def decodeFrame(value):
    text = value.decode('ascii')
    if len(text) != FRAME_LENGTH or text[0] != '*' or text[6] != ';' or text[12] != ';' or text[19] != '\n':
        return None
    return {
        'length_mm': int(text[1:6])/10,
        'field_b': text[7:12],
        'field_c': text[13:17],
        'button': text[17],
        'unit': text[18],
    }


def stamp(now):
    millis = int(now*1000) % 1000
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now)) + f'.{millis:03d}'


def saveMeasurement(now, frame):
    os.makedirs(os.path.dirname(SAVES_PATH), exist_ok=True)
    is_new = not os.access(SAVES_PATH, os.F_OK)
    handle = open(SAVES_PATH, 'a')
    if is_new:
        handle.write('time,length_mm,field_b,field_c,display_unit\n')
    handle.write(f'{stamp(now)},{frame["length_mm"]:.1f},{frame["field_b"]},{frame["field_c"]},{frame["unit"]}\n')
    handle.close()


def readTape(fd):
    pdu = struct.pack('<BH', ATT_WRITE_REQ, CCCD_HANDLE) + b'\x01\x00'
    os.write(fd, pdu)
    last_length = None
    last_button = 'P'
    last_fields = None
    while True:
        # The tape ends a session by going silent; the kernel reports that as an error or an empty read.
        pdu = os.read(fd, 64)
        if len(pdu) == 0:
            return
        if pdu[0] == ATT_WRITE_RSP:
            continue
        # The tape asks for a larger MTU right after connecting (02 0f 02 = 527); frames fit the default 23.
        if pdu[0] == ATT_EXCHANGE_MTU_REQ:
            os.write(fd, struct.pack('<BH', ATT_EXCHANGE_MTU_RSP, ATT_DEFAULT_MTU))
            continue
        if pdu[0] != ATT_NOTIFY or pdu[1] | (pdu[2] << 8) != NOTIFY_HANDLE:
            print(f'unexpected pdu {pdu.hex(" ")}', flush=True)
            continue
        value = pdu[3:]
        if value == bytes(FRAME_LENGTH):
            continue
        frame = decodeFrame(value)
        if frame == None:
            print(f'unexpected frame {value.hex(" ")}', flush=True)
            continue
        now = time.time()
        fields = (frame['field_b'], frame['field_c'], frame['unit'])
        if fields != last_fields:
            print(f'{stamp(now)} fields b={frame["field_b"]} c={frame["field_c"]} unit={frame["unit"]}', flush=True)
            last_fields = fields
        if frame['length_mm'] != last_length:
            print(f'{stamp(now)} {frame["length_mm"]:.1f} mm', flush=True)
            last_length = frame['length_mm']
        # One saved row per press; the tape repeats the S frame for about a second.
        if frame['button'] == 'S' and last_button != 'S':
            saveMeasurement(now, frame)
            print(f'{stamp(now)} saved {frame["length_mm"]:.1f} mm', flush=True)
        last_button = frame['button']


def main():
    addr_text = TAPE_ADDR
    if len(sys.argv) > 1:
        addr_text = sys.argv[1]
    print(f'waiting for tape {addr_text}; pull the tape or press a button to wake it', flush=True)
    while True:
        waitAdvertising(addr_text)
        fd, error = openAtt(addr_text)
        if error == 0:
            print(f'{stamp(time.time())} connected', flush=True)
            try:
                readTape(fd)
                print(f'{stamp(time.time())} disconnected', flush=True)
            except OSError as failure:
                print(f'{stamp(time.time())} disconnected: {failure.strerror}', flush=True)
        else:
            print(f'{stamp(time.time())} connect failed: {os.strerror(error)}', flush=True)
        os.close(fd)
        time.sleep(RETRY_SECONDS)


if __name__ == '__main__':
    main()
