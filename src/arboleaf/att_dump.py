import struct
import sys
import time

# Dumps every ATT PDU in an Android btsnoop (H4) capture, skipping the scale's repeated weight frames.
# Columns: local wall clock, seconds since capture start, direction (tx = phone to scale), bytes.
SCALE_ADDR = bytes(reversed(bytes.fromhex('ff0300761742')))
BTSNOOP_EPOCH_US = 0x00DCDDB30F2F8000  # btsnoop timestamps count microseconds from year 0


def clock(stamp):
    return time.strftime('%H:%M:%S', time.localtime((stamp - BTSNOOP_EPOCH_US)/1e6))

path = sys.argv[1]
handle = open(path, 'rb')
data = handle.read()
handle.close()

offset = 16
first_time = None
scale_handles = set()
weight_frames = 0
continuations = 0
while offset < len(data):
    orig_len, incl_len, flags, drops, stamp = struct.unpack('>IIIIq', data[offset:offset + 24])
    record = data[offset + 24:offset + 24 + incl_len]
    offset += 24 + incl_len
    if first_time == None:
        first_time = stamp
    seconds = (stamp - first_time)/1e6
    received = flags & 1
    if incl_len != orig_len:
        print(f'{clock(stamp)} {seconds:9.3f} truncated record {incl_len}/{orig_len}')
    if record[0] == 0x04 and record[1] == 0x3E:
        subevent = record[3]
        if subevent in (0x01, 0x0A):
            conn_handle = struct.unpack('<H', record[5:7])[0]
            peer = record[9:15]
            if peer == SCALE_ADDR:
                scale_handles.add(conn_handle)
                print(f'{clock(stamp)} {seconds:9.3f} LE connect complete status={record[4]:02x} handle={conn_handle:#x}')
        continue
    if record[0] == 0x04 and record[1] == 0x05:
        conn_handle = struct.unpack('<H', record[4:6])[0]
        if conn_handle in scale_handles:
            print(f'{clock(stamp)} {seconds:9.3f} disconnect handle={conn_handle:#x} reason={record[6]:02x}')
        continue
    if record[0] != 0x02:
        continue
    handle_flags, acl_length = struct.unpack('<HH', record[1:5])
    conn_handle = handle_flags & 0x0FFF
    if conn_handle not in scale_handles:
        continue
    if (handle_flags >> 12) & 0x3 == 0x1:
        continuations += 1
        continue
    l2cap_length, cid = struct.unpack('<HH', record[5:9])
    payload = record[9:]
    if cid != 4:
        print(f'{clock(stamp)} {seconds:9.3f} {"rx" if received else "tx"} L2CAP cid={cid:#x} {payload.hex(" ")}')
        continue
    opcode = payload[0]
    if opcode == 0x1B and len(payload) >= 4 and payload[3] == 0x10:
        weight_frames += 1
        continue
    print(f'{clock(stamp)} {seconds:9.3f} {"rx" if received else "tx"} ATT {payload.hex(" ")}')

print(f'weight frames skipped: {weight_frames}, ACL continuations skipped: {continuations}')
