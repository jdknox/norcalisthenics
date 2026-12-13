import struct
import sys

# Usage: trim_snoop.py BTSNOOP_LOG OUTPUT ADDRESS
# Writes a btsnoop file with only the LE connections to ADDRESS: their connect and disconnect
# events and every ACL packet on their connection handles. The output still opens in Wireshark
# and att_dump.py, without the phone's other Bluetooth traffic.


def addressText(peer):
    return ':'.join(f'{byte:02X}' for byte in reversed(peer))

if len(sys.argv) != 4:
    sys.exit('Usage: trim_snoop.py BTSNOOP_LOG OUTPUT ADDRESS')
input_path, output_path, wanted_address = sys.argv[1], sys.argv[2], sys.argv[3].upper()
handle = open(input_path, 'rb')
data = handle.read()
handle.close()

output = bytearray(data[:16])
offset = 16
kept = 0
total = 0
# Handles are reused after a disconnect, so a handle only counts while its connection is open.
open_handles = set()
while offset < len(data):
    orig_len, incl_len, flags, drops, stamp = struct.unpack('>IIIIq', data[offset:offset + 24])
    record_end = offset + 24 + incl_len
    record = data[offset + 24:record_end]
    total += 1
    keep = False
    if len(record) >= 15 and record[0] == 0x04 and record[1] == 0x3E and record[3] in (0x01, 0x0A):
        if addressText(record[9:15]) == wanted_address and record[4] == 0x00:
            open_handles.add(struct.unpack('<H', record[5:7])[0])
            keep = True
    elif len(record) >= 7 and record[0] == 0x04 and record[1] == 0x05:
        conn_handle = struct.unpack('<H', record[4:6])[0]
        if conn_handle in open_handles:
            open_handles.discard(conn_handle)
            keep = True
    elif len(record) >= 3 and record[0] == 0x02:
        conn_handle = struct.unpack('<H', record[1:3])[0] & 0x0FFF
        keep = conn_handle in open_handles
    if keep:
        output += data[offset:record_end]
        kept += 1
    offset = record_end

handle = open(output_path, 'wb')
handle.write(output)
handle.close()
print(f'{output_path}: kept {kept} of {total} records ({len(output)} of {len(data)} bytes)')
