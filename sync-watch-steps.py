#!/usr/bin/env python3

import argparse
from datetime import datetime
import json
import sqlite3
import tempfile
import urllib.request
from zipfile import ZipFile
from zoneinfo import ZoneInfo


WATCH_TIME_ZONE = ZoneInfo('America/Mexico_City')
STEPS_URL = 'http://127.0.0.1:8010/api/storage?key=watch-steps%3Av1'


def readDailySteps(backup, device_name):
    archive = ZipFile(backup)
    database = tempfile.NamedTemporaryFile()
    database.write(archive.read('database/Gadgetbridge'))
    database.flush()
    archive.close()

    connection = sqlite3.connect('file:' + database.name + '?mode=ro', uri=True)
    rows = connection.execute(
        'SELECT sample.TIMESTAMP, sample.STEPS FROM COLMI_ACTIVITY_SAMPLE AS sample '
        'JOIN DEVICE AS device ON device._id = sample.DEVICE_ID '
        'WHERE device.NAME = ? ORDER BY sample.TIMESTAMP',
        (device_name,)
    )
    daily_steps = {}
    for timestamp, steps in rows:
        date = datetime.fromtimestamp(timestamp, WATCH_TIME_ZONE).date().isoformat()
        daily_steps[date] = daily_steps.get(date, 0) + steps

    connection.close()
    database.close()
    if not daily_steps:
        raise SystemExit(f'No step samples for {device_name} in {backup}')
    return daily_steps


def syncDailySteps(daily_steps, url):
    response = urllib.request.urlopen(url, timeout=10)
    stored = json.load(response)
    response.close()
    previous_steps = json.loads(stored['value']) if stored['value'] else {}
    merged_steps = previous_steps.copy()
    merged_steps.update(daily_steps)
    if merged_steps == previous_steps:
        return

    request = urllib.request.Request(
        url, data=json.dumps(merged_steps).encode('utf-8'), method='POST',
        headers={'Content-Type': 'application/json', 'If-Match': stored['revision']}
    )
    response = urllib.request.urlopen(request, timeout=10)
    response.close()
    print(f'Synced steps for {len(merged_steps)} dates')


def main():
    parser = argparse.ArgumentParser(description='Sync daily Gadgetbridge step totals to protein storage.')
    parser.add_argument('backup')
    parser.add_argument('--device', default='H59_D003')
    parser.add_argument('--url', default=STEPS_URL)
    args = parser.parse_args()
    syncDailySteps(readDailySteps(args.backup, args.device), args.url)


if __name__ == '__main__':
    main()
