import asyncio
import csv
import logging
import signal
import sys
import time
from datetime import datetime, timezone

from bleak.backends.scanner import get_platform_scanner_backend_type
from bleak.exc import BleakDBusError
from etekcity_esf551_ble import IMPEDANCE_KEY, WEIGHT_KEY, ESF551Scale, WeightUnit


HOUSEHOLD_MAX_KG = 71
CSV_HEADER = ['unix_timestamp', 'iso8601_timestamp', 'weight_kg', 'impedance_ohms']
# The Pi's kernel (6.1) pauses the scan to open any LE connection and doesn't resume it while that
# connection stays up (e.g. the kitchen scale logger's), so restart the scan when it goes silent.
STALLED_SCAN_SECONDS = 60
SCAN_CHECK_SECONDS = 10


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

    last_advertisement_time = time.monotonic()

    def noteAdvertisement(device, advertisement_data):
        nonlocal last_advertisement_time
        last_advertisement_time = time.monotonic()

    # The BLE library keeps scanning and connects when the scale advertises. Our own scanner
    # backend also sees every other device's advertisements, which shows the scan is alive.
    PlatformScanner, _ = get_platform_scanner_backend_type()
    scanner = PlatformScanner(noteAdvertisement, None, 'active', bluez={})
    scale = ESF551Scale(scale_address, recordMeasurement, bleak_scanner_backend=scanner)
    scale.display_unit = WeightUnit.KG
    await scale.async_start()
    print(f'Listening for {scale_address}, writing scale CSVs alongside {csv_path}', flush=True)
    while not quit_event.is_set():
        try:
            await asyncio.wait_for(quit_event.wait(), SCAN_CHECK_SECONDS)
        except asyncio.TimeoutError:
            pass
        silent_seconds = time.monotonic() - last_advertisement_time
        if not quit_event.is_set() and silent_seconds > STALLED_SCAN_SECONDS:
            print(f'No advertisements for {silent_seconds:.0f} s, restarting the scan', flush=True)
            # BlueZ may have ended the discovery itself (2026-12-25 00:48:06), and StopDiscovery then
            # fails. bleak has already dropped its callbacks and stop handle by then, so starting
            # again is clean.
            try:
                await scale.async_stop()
            except BleakDBusError as error:
                if error.dbus_error != 'org.bluez.Error.Failed':
                    raise
                print(f'Scan was already stopped: {error}', flush=True)
            await scale.async_start()
            last_advertisement_time = time.monotonic()
    await scale.async_stop()
    for csv_file, _ in outputs.values():
        csv_file.close()


if __name__ == '__main__':
    if len(sys.argv) != 3:
        sys.exit('Usage: pi_scale_logger.py SCALE_BLUETOOTH_ADDRESS CSV_PATH')

    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
