import asyncio
import csv
import signal
import sys
import time
from datetime import datetime, timezone

from etekcity_esf551_ble import (
    IMPEDANCE_KEY,
    WEIGHT_KEY,
    ESF551Scale,
    ScaleData,
    WeightUnit,
)

async def main():
    script_path = __file__
    if '/' in script_path:
        script_directory = script_path.rsplit('/', 1)[0]
    else:
        script_directory = '.'
    csv_path = f'{script_directory}/impedance_data.csv'
    csv_file = open(csv_path, 'a', newline='')
    csv_writer = csv.writer(csv_file)

    if csv_file.tell() == 0:
        csv_writer.writerow(['unix_timestamp', 'iso8601_timestamp', 'weight_kg', 'impedance_ohms'])
        csv_file.flush()

    quit_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    stdin_fd = sys.stdin.fileno()

    def request_quit():
        quit_event.set()

    def read_command():
        command = sys.stdin.readline()
        if command == '':
            loop.remove_reader(stdin_fd)
            return
        if command.strip().lower() == 'q':
            quit_event.set()

    loop.add_signal_handler(signal.SIGINT, request_quit)
    loop.add_reader(stdin_fd, read_command)

    def notification_callback(data: ScaleData):
        if IMPEDANCE_KEY not in data.measurements:
            return

        unix_timestamp = round(time.time())
        iso8601_timestamp = datetime.fromtimestamp(
            unix_timestamp, timezone.utc).astimezone().isoformat()
        weight_kg = f'{data.measurements[WEIGHT_KEY]:.3f}'
        row = [
            unix_timestamp,
            iso8601_timestamp,
            weight_kg,
            data.measurements[IMPEDANCE_KEY],
        ]
        csv_writer.writerow(row)
        csv_file.flush()
        print(*row, sep=',', flush=True)

    # Create scale (replace XX:XX:XX:XX:XX:XX with your scale's Bluetooth address)
    scale = ESF551Scale('D0:4D:00:3B:3F:58', notification_callback)
    scale.display_unit = WeightUnit.KG  # Set display unit to kilograms

    await scale.async_start()
    print('Logging scale data. Press q then Enter or Ctrl-C to quit.', flush=True)
    await quit_event.wait()
    loop.remove_reader(stdin_fd)
    loop.remove_signal_handler(signal.SIGINT)
    await scale.async_stop()
    csv_file.close()

asyncio.run(main())
