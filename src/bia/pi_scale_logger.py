import asyncio
import csv
import logging
import signal
import sys
import time
from datetime import datetime, timezone

from etekcity_esf551_ble import IMPEDANCE_KEY, WEIGHT_KEY, ESF551Scale, WeightUnit


HOUSEHOLD_MAX_KG = 71
CSV_HEADER = ['unix_timestamp', 'iso8601_timestamp', 'weight_kg', 'impedance_ohms']


async def main(scale_address, csv_path):
    quit_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGINT, quit_event.set)
    loop.add_signal_handler(signal.SIGTERM, quit_event.set)

    directory, separator, impedance_filename = csv_path.rpartition('/')
    csv_directory = directory + separator
    weight_path = csv_directory + 'weight_only.csv'
    household_impedance_path = csv_directory + 'household_' + impedance_filename
    household_weight_path = csv_directory + 'household_weight_only.csv'
    outputs = {}
    for path in (csv_path, weight_path, household_impedance_path, household_weight_path):
        csv_file = open(path, 'a', encoding='utf-8', newline='')
        csv_writer = csv.writer(csv_file, lineterminator='\n')
        if csv_file.tell() == 0:
            csv_writer.writerow(CSV_HEADER)
            csv_file.flush()
        outputs[path] = (csv_file, csv_writer)

    def recordMeasurement(data):
        if quit_event.is_set():
            return

        weight_kg = data.measurements[WEIGHT_KEY]
        impedance = data.measurements.get(IMPEDANCE_KEY)
        if weight_kg < HOUSEHOLD_MAX_KG:
            path = household_weight_path if impedance == None else household_impedance_path
        else:
            path = weight_path if impedance == None else csv_path

        unix_timestamp = round(time.time())
        local_time = datetime.fromtimestamp(unix_timestamp, timezone.utc).astimezone()
        row = [unix_timestamp, local_time.isoformat(), f'{weight_kg:.3f}', impedance if impedance != None else '']
        csv_file, csv_writer = outputs[path]
        csv_writer.writerow(row)
        csv_file.flush()
        print(*row, sep=',', flush=True)

    # The BLE library keeps scanning and connects when the scale advertises.
    scale = ESF551Scale(scale_address, recordMeasurement)
    scale.display_unit = WeightUnit.KG
    await scale.async_start()
    print(f'Listening for {scale_address}, writing scale CSVs alongside {csv_path}', flush=True)
    await quit_event.wait()
    await scale.async_stop()
    for csv_file, _ in outputs.values():
        csv_file.close()


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('Usage: pi_scale_logger.py SCALE_BLUETOOTH_ADDRESS CSV_PATH')

    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
