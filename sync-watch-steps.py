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
    exported_at = archive.comment.decode('utf-8').strip().rsplit(' from ', 1)[1]
    backup_updated_at = datetime.fromisoformat(exported_at.replace('Z', '+00:00')).isoformat(timespec='seconds')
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
    return daily_steps, backup_updated_at


def syncDailySteps(daily_steps, backup_updated_at, url):
    response = urllib.request.urlopen(url, timeout=10)
    stored = json.load(response)
    response.close()
    previous_steps = json.loads(stored['value']) if stored['value'] else {}
    previous_status = stored.get('watch_status') or {}
    previous_backup = previous_status.get('gadgetbridge_updated_at', '')
    if backup_updated_at < previous_backup:
        raise SystemExit(f'Gadgetbridge backup {backup_updated_at} predates the last import ({previous_backup})')
    merged_steps = previous_steps.copy()
    merged_steps.update(daily_steps)
    if merged_steps == previous_steps and backup_updated_at == previous_backup:
        return

    request = urllib.request.Request(
        url, data=json.dumps(merged_steps).encode('utf-8'), method='POST',
        headers={
            'Content-Type': 'application/json',
            'If-Match': stored['revision'],
            'X-Gadgetbridge-Updated-At': backup_updated_at
        }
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
    daily_steps, backup_updated_at = readDailySteps(args.backup, args.device)
    syncDailySteps(daily_steps, backup_updated_at, args.url)


if __name__ == '__main__':
    main()
