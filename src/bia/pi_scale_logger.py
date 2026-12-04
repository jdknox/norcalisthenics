import asyncio
import csv
import logging
import signal
import sys
import time
from datetime import datetime, timezone

from etekcity_esf551_ble import IMPEDANCE_KEY, WEIGHT_KEY, ESF551Scale, WeightUnit


async def main(scale_address, csv_path):
    quit_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGINT, quit_event.set)
    loop.add_signal_handler(signal.SIGTERM, quit_event.set)

    csv_file = open(csv_path, 'a', encoding='utf-8', newline='')
    csv_writer = csv.writer(csv_file, lineterminator='\n')
    if csv_file.tell() == 0:
        csv_writer.writerow(['unix_timestamp', 'iso8601_timestamp', 'weight_kg', 'impedance_ohms'])
        csv_file.flush()

    def recordMeasurement(data):
        if quit_event.is_set() or IMPEDANCE_KEY not in data.measurements:
            return

        unix_timestamp = round(time.time())
        local_time = datetime.fromtimestamp(unix_timestamp, timezone.utc).astimezone()
        weight_kg = f'{data.measurements[WEIGHT_KEY]:.3f}'
        row = [unix_timestamp, local_time.isoformat(), weight_kg, data.measurements[IMPEDANCE_KEY]]
        csv_writer.writerow(row)
        csv_file.flush()
        print(*row, sep=',', flush=True)

    # The BLE library keeps scanning and connects when the scale advertises.
    scale = ESF551Scale(scale_address, recordMeasurement)
    scale.display_unit = WeightUnit.KG
    await scale.async_start()
    print(f'Listening for {scale_address}, appending to {csv_path}', flush=True)
    await quit_event.wait()
    await scale.async_stop()
    csv_file.close()


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('Usage: pi_scale_logger.py SCALE_BLUETOOTH_ADDRESS CSV_PATH')

    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
