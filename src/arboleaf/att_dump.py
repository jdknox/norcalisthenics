import struct
import sys
import time

# Usage: att_dump.py BTSNOOP_LOG [ADDRESS]
# Dumps every ATT PDU in an Android btsnoop (H4) capture for the LE device at ADDRESS, or for
# every LE connection when ADDRESS is omitted (connect lines show each peer's address).
# The CK10G's repeated weight frames are skipped.
# Columns: local wall clock, seconds since capture start, direction (tx = phone to device), bytes.
CK10G_ADDRESS = 'FF:03:00:76:17:42'
BTSNOOP_EPOCH_US = 0x00DCDDB30F2F8000  # btsnoop timestamps count microseconds from year 0


def clock(stamp):
    return time.strftime('%H:%M:%S', time.localtime((stamp - BTSNOOP_EPOCH_US)/1e6))


def addressText(peer):
    return ':'.join(f'{byte:02X}' for byte in reversed(peer))

if len(sys.argv) not in (2, 3):
    sys.exit('Usage: att_dump.py BTSNOOP_LOG [ADDRESS]')
path = sys.argv[1]
wanted_address = sys.argv[2].upper() if len(sys.argv) == 3 else None
is_ck10g = {}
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
            peer = addressText(record[9:15])
            if wanted_address == None or peer == wanted_address:
                scale_handles.add(conn_handle)
                is_ck10g[conn_handle] = peer == CK10G_ADDRESS
                print(f'{clock(stamp)} {seconds:9.3f} LE connect complete {peer} status={record[4]:02x} handle={conn_handle:#x}')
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
    if is_ck10g[conn_handle] and opcode == 0x1B and len(payload) >= 4 and payload[3] == 0x10:
        weight_frames += 1
        continue
    print(f'{clock(stamp)} {seconds:9.3f} {conn_handle:#05x} {"rx" if received else "tx"} ATT {payload.hex(" ")}')

print(f'CK10G weight frames skipped: {weight_frames}, ACL continuations skipped: {continuations}')
