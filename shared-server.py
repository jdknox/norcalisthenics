#!/usr/bin/env python3

# > [!WARNING]
# > ⚠️ **AI-gerenated Code:**

import base64
import contextlib
import csv
import glob
import gzip
import hashlib
import http.client
import http.server
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

# The CS10E logger's module owns its measurement files' format and location.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + '/src/arboleaf')
import cs10e_probe


default_host = '0.0.0.0'
default_port = 8010
BODY_COMP_ESTIMATES_KEY = 'body-comp-estimates:v1'
BODY_COMP_HISTORY_KEY = 'body-comp-estimates-history:v1'
BODY_COMP_SNAPSHOTS_KEY = 'body-comp-model-snapshots:v1'
BODY_COMP_TIME_ZONE = ZoneInfo('America/Mexico_City')
WATCH_STEPS_KEY = 'watch-steps:v1'
WATCH_STEPS_STATUS_KEY = 'watch-steps-status:v1'
SCALE_CLOTHING_GRAMS = 150
SCALE_GROUP_SECONDS = 120
SCALE_GROUP_GRAMS = 250
SCALE_MIN_WEIGHT_KG = 71
SCALE_RESTORE_KEY = 'protein-restored-scale:v1'
# cs10e_weight_only.csv held CS10E weigh-ins until 2026-12-13; backups made before then still have it.
SCALE_CSV_FILES = ('impedance_data.csv', 'weight_only.csv', 'household_impedance_data.csv', 'household_weight_only.csv', 'cs10e_weight_only.csv', 'cs10e_step_ons.csv')
# The files with the user's own weigh-ins and the scale that wrote each.
SCALE_OWN_CSV_FILES = {'impedance_data.csv': 'etekcity', 'weight_only.csv': 'etekcity', 'cs10e_weight_only.csv': 'cs10e', 'cs10e_step_ons.csv': 'cs10e'}
CS10E_STEP_ON_FILE = 'cs10e_step_ons.csv'
SCALE_CSV_HEADER = ['unix_timestamp', 'iso8601_timestamp', 'weight_kg', 'impedance_ohms']
scale_csv_directory = os.environ['HOME'] + '/.local/share/norcalisthenics/bia'


def fileExists(path):
    if not path:
        return False

    matches = glob.glob(path)
    return len(matches) > 0


def readTextFile(path):
    handle = open(path, 'r', encoding='utf-8')
    text = handle.read()
    handle.close()
    return text


def writeTextFile(path, text):
    handle = open(path, 'w', encoding='utf-8', newline='')
    handle.write(text)
    handle.close()


def readRequestText(handler):
    length_text = handler.headers.get('Content-Length', '0')
    length = int(length_text)
    raw_body = handler.rfile.read(length)
    return raw_body.decode('utf-8')


def noCacheHeaders(handler):
    handler.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0, private')
    handler.send_header('Pragma', 'no-cache')
    handler.send_header('Expires', '0')
    handler.send_header('Surrogate-Control', 'no-store')


def pantryFoodIcons():
    path = 'docs/pantry-food-icons.csv'
    icons = {}
    if not fileExists(path):
        return icons
    source = io.StringIO(readTextFile(path).lstrip('\ufeff'))
    for row in csv.DictReader(source):
        name = row['Name'].strip().lower()
        icon = row['Icon'].strip()
        if name and icon:
            icons[name] = icon
    return icons


def siteVersion():
    # deploy.sh writes deploy-version.json on the Pi; a local checkout asks git.
    if os.access('deploy-version.json', os.F_OK):
        handle = open('deploy-version.json', encoding='utf-8')
        deployed = json.load(handle)
        handle.close()
        message = deployed['message']
        if deployed['wip']:
            message = f"WIP on {deployed['commit'][:7]}: {', '.join(deployed['wip'])}\n\n{message}"
        return deployed['version'], message
    commit_info = subprocess.check_output(['git', 'log', '-1', '--format=%cI%n%B'], text=True)
    return commit_info.split('\n', 1)


def versionHtmlScripts(html_text):
    version_marker = "const PROTEIN_VERSION = 'unversioned';"
    if version_marker in html_text:
        commit_date, commit_message = siteVersion()
        html_text = html_text.replace(version_marker, f"const PROTEIN_VERSION = '{commit_date}';")
        message_json = json.dumps(commit_message.strip()).replace('<', '\\u003c')
        html_text = html_text.replace("const PROTEIN_COMMIT_MESSAGE = '';", f'const PROTEIN_COMMIT_MESSAGE = {message_json};')

        # Deliver essential protein resources with the page, so partial asset
        # failures cannot leave a working UI without styles or sync support.
        css_start = html_text.index('<link rel="stylesheet" href="protein.css')
        css_end = html_text.index('>', css_start) + 1
        css_text = readTextFile('protein.css')
        for font in ('roboto-condensed-latin.woff2', 'iosevka-latin.woff2'):
            font_path = 'assets/protein-fonts/' + font
            if not os.access(font_path, os.R_OK):
                continue
            font_file = open(font_path, 'rb')
            font_data = base64.b64encode(font_file.read()).decode('ascii')
            font_file.close()
            css_text = css_text.replace(f"url('{font_path}')", f"url('data:font/woff2;base64,{font_data}')")
        html_text = html_text[:css_start] + '<style id="protein-styles">\n' + css_text + '\n</style>' + html_text[css_end:]
        storage_script = readTextFile('protein-shared-storage.js')
        html_text = html_text.replace('<script src="protein-shared-storage.js"></script>', '<script id="protein-storage">\n' + storage_script + '\n</script>')
        icon_marker = 'const QUICK_LOG_ICONS_BY_NAME = {};'
        icon_entries = json.dumps(list(pantryFoodIcons().items())).replace('<', '\\u003c')
        html_text = html_text.replace(icon_marker, f'const QUICK_LOG_ICONS_BY_NAME = Object.fromEntries({icon_entries});')

    nonce = str(time.time_ns())
    css_start = 'href="protein.css'
    css_index = html_text.find(css_start)
    if css_index >= 0:
        css_end = html_text.index('"', css_index + len(css_start))
        css_hash = hashlib.sha256(readTextFile('protein.css').encode('utf-8')).hexdigest()[:16]
        html_text = html_text[:css_index] + f'href="protein.css?v={css_hash}' + html_text[css_end:]
    script_names = [
        'shared-storage.js',
        'data/workout-exercises.js',
        'workout-sample.js',
        'workout-sheets.js',
        'workout-render.js',
        'workout-recorder.js',
        'protein-shared-storage.js'
    ]
    i = 0

    for i in range(len(script_names)):
        name = script_names[i]
        html_text = html_text.replace(f'src="{name}"', f'src="{name}?v={nonce}"')

    return html_text


def writeHtml(handler, path):
    html_text = readTextFile(path)
    body = versionHtmlScripts(html_text).encode('utf-8')
    handler.send_response(200)
    handler.send_header('Content-Type', 'text/html; charset=utf-8')
    body = compressResponseBody(handler, body)
    handler.send_header('Content-Length', str(len(body)))
    # handler.send_header('Clear-Site-Data', '"cache"')
    noCacheHeaders(handler)
    handler.end_headers()
    handler.wfile.write(body)


def writePlainText(handler, code, text, content_type):
    body = text.encode('utf-8')
    handler.send_response(code)
    handler.send_header('Content-Type', content_type)
    body = compressResponseBody(handler, body)
    handler.send_header('Content-Length', str(len(body)))
    noCacheHeaders(handler)
    handler.end_headers()
    handler.wfile.write(body)


def compressResponseBody(handler, body):
    handler.send_header('Vary', 'Accept-Encoding')
    if len(body) < 1024:
        return body
    for encoding in handler.headers.get('Accept-Encoding', '').split(','):
        parts = encoding.strip().split(';')
        if parts[0] == 'gzip' and 'q=0' not in [part.strip() for part in parts[1:]]:
            handler.send_header('Content-Encoding', 'gzip')
            return gzip.compress(body, compresslevel=5)
    return body


def writeJsonText(handler, code, value):
    text = json.dumps(value)
    return writePlainText(handler, code, text, 'application/json; charset=utf-8')


def writePolledJson(handler, value, headers=()):
    # Pages poll these; an unchanged value answers 304 without the body.
    text = json.dumps(value)
    etag = '"' + hashlib.sha256(text.encode()).hexdigest()[:32] + '"'
    unchanged = handler.headers.get('If-None-Match') == etag
    handler.send_response(304 if unchanged else 200)
    handler.send_header('ETag', etag)
    for name, content in headers:
        handler.send_header(name, content)
    if unchanged:
        noCacheHeaders(handler)
        handler.end_headers()
        return
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    body = compressResponseBody(handler, text.encode())
    handler.send_header('Content-Length', str(len(body)))
    noCacheHeaders(handler)
    handler.end_headers()
    handler.wfile.write(body)


def readStorageFile(path):
    if not fileExists(path):
        return ''

    return readTextFile(path)


def writeStorageFile(path, text):
    temp_path, backup_path = f'{path}.tmp', f'{path}.0.bak'
    writeTextFile(temp_path, text)

    if fileExists(backup_path):
        backup_1 = f'{path}.1.bak'
        os.replace(backup_path, backup_1)

    if fileExists(path):
        os.replace(path, backup_path)

    os.replace(temp_path, path)


def readSharedStorageFile():
    if not fileExists(shared_storage_file):
        return {}

    text = readTextFile(shared_storage_file)
    if not text.strip():
        return {}

    return json.loads(text)


def readSharedStorageSnapshot():
    storage_lock.acquire()
    try:
        return readSharedStorageFile()
    finally:
        storage_lock.release()


def addBodyCompSnapshot(history, estimates):
    if not isinstance(estimates, dict) or estimates.get('version') != 1:
        return

    timestamp = estimates.get('updated_at')
    if not isinstance(timestamp, str) or not timestamp:
        return
    updated_at = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    if not updated_at.tzinfo:
        return
    date = updated_at.astimezone(BODY_COMP_TIME_ZONE).date().isoformat()
    previous = history.get(date)
    if previous and updated_at <= datetime.fromisoformat(previous['updated_at'].replace('Z', '+00:00')):
        return
    history[date] = estimates


def bodyCompEstimateHistory(data):
    history = (data.get(BODY_COMP_SNAPSHOTS_KEY) or {}).copy()
    legacy_history = data.get(BODY_COMP_HISTORY_KEY)
    if isinstance(legacy_history, dict):
        for estimates in legacy_history.values():
            addBodyCompSnapshot(history, estimates)
    addBodyCompSnapshot(history, data.get(BODY_COMP_ESTIMATES_KEY))
    return history


def bodyCompUpdatedAt(value):
    timestamp = value.get('updated_at') if isinstance(value, dict) else None
    if not isinstance(timestamp, str) or not timestamp:
        return None
    try:
        updated_at = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
    except ValueError:
        return None
    return updated_at if updated_at.tzinfo else None


def validBodyCompRestore(restore):
    if not isinstance(restore, dict):
        return False
    totals = restore.get('daily_totals')
    if totals != None and (not validBodyCompDailyHistory(totals) or not bodyCompUpdatedAt(totals)):
        return False
    snapshots = restore.get('model_snapshots') or {}
    if not isinstance(snapshots, dict):
        return False
    return all(isinstance(value, dict) and value.get('version') == 1 and bodyCompUpdatedAt(value) for value in snapshots.values())


def restoreBodyComp(data, restore):
    # A backup only fills what the desktop model's output on the Pi lacks or replaces older copies;
    # the desktop artifact's later posts still win by updated_at.
    history = bodyCompEstimateHistory(data)
    for estimates in (restore.get('model_snapshots') or {}).values():
        addBodyCompSnapshot(history, estimates)
    data[BODY_COMP_SNAPSHOTS_KEY] = history
    newest = max(history.values(), key=bodyCompUpdatedAt, default=None)
    current = data.get(BODY_COMP_ESTIMATES_KEY)
    if newest and (not bodyCompUpdatedAt(current) or bodyCompUpdatedAt(newest) > bodyCompUpdatedAt(current)):
        data[BODY_COMP_ESTIMATES_KEY] = newest
    totals = restore.get('daily_totals')
    current = data.get(BODY_COMP_HISTORY_KEY)
    if totals and (not bodyCompUpdatedAt(current) or bodyCompUpdatedAt(totals) > bodyCompUpdatedAt(current)):
        data[BODY_COMP_HISTORY_KEY] = totals


def validBodyCompDailyHistory(value):
    if not isinstance(value, dict) or value.get('version') != 1:
        return False
    burn = value.get('burn_kcal')
    return isinstance(burn, list) and len(burn) > 0 and value.get('days') == len(burn)


def writeSharedStorageFile(data):
    text = json.dumps(data, indent=2, sort_keys=True) + '\n'
    writeStorageFile(shared_storage_file, text)


def storageResponseValue(value):
    if value == None:
        return None

    if isinstance(value, str):
        return value

    return json.dumps(value)


def storageRevision(value):
    text = json.dumps(value, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def parseStorageValue(text):
    return json.loads(text)


def roundProteinExportNumber(value):
    whole = math.floor(value)
    return whole + int(value - whole >= 0.5)


def formatProteinExportNumber(value, places):
    # Match JavaScript toFixed, including ties on the stored binary value.
    return str(Decimal.from_float(float(value or 0)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def knownIngredientGrams(snapshot):
    grams = snapshot.get('grams')
    if grams != None:
        return float(grams or 0)

    grams = 0.0
    for ingredient in snapshot.get('ingredients') or []:
        grams += knownIngredientGrams(ingredient)
    return grams


def proteinLogEntries(day, pantry_items):
    if isinstance(day, list):
        return day

    entries = []
    for key, count in day.items():
        item = pantry_items.get(key, {})
        for _ in range(math.ceil(float(count or 0))):
            entries.append({'item_key': key, 'grams': item.get('scoop_g'),
                            'protein_g': item.get('protein_g'), 'kcal': item.get('kcal')})
    return entries


def pantryNutrientAmount(item_key, grams, ingredients, pantry_items, field):
    if ingredients:
        total = 0.0
        for ingredient in ingredients:
            amount = pantryNutrientAmount(ingredient.get('item_key'), ingredient.get('grams'),
                                          ingredient.get('ingredients'), pantry_items, field)
            if amount == None:
                return None
            total += amount
        return total

    if grams == None or not isinstance(grams, (int, float)) or not math.isfinite(grams) or grams < 0:
        return None
    if grams == 0:
        return 0
    item = pantry_items.get(item_key)
    if not item:
        return None
    density = item.get(field)
    if not isinstance(density, (int, float)) or not math.isfinite(density) or density < 0:
        return None
    return density*grams/100


def currentRecipeNutrientAmount(item_key, grams, pantry_items, field, trail):
    item = pantry_items.get(item_key)
    if not item or not isinstance(item.get('ingredients'), list):
        return pantryNutrientAmount(item_key, grams, None, pantry_items, field)
    if item_key in trail or grams == None or not isinstance(grams, (int, float)) or not math.isfinite(grams) or grams < 0:
        return None
    if grams == 0:
        return 0
    if not item['ingredients']:
        return None
    yield_g = item.get('yield_g')
    if not isinstance(yield_g, (int, float)) or not math.isfinite(yield_g) or yield_g <= 0:
        return None
    total = 0.0
    for ingredient in item['ingredients']:
        ingredient_g = ingredient.get('grams')
        if not isinstance(ingredient_g, (int, float)) or not math.isfinite(ingredient_g) or ingredient_g < 0:
            return None
        amount = currentRecipeNutrientAmount(ingredient.get('item_key'), ingredient_g*grams/yield_g,
                                             pantry_items, field, trail + [item_key])
        if amount == None:
            return None
        total += amount
    return total


def buildProteinPantryNutritionCSV(payload):
    pantry_items = {}
    for item in payload.get('scoop_items') or []:
        pantry_items.setdefault(item['key'], item)

    deleted_ids = set()
    for key, deleted in (payload.get('deleted_log_entry_ids') or {}).items():
        if deleted:
            deleted_ids.add(key)
    for key, record in (payload.get('deleted_log_entries') or {}).items():
        if record and record.get('date') and (record.get('entry') or {}).get('id'):
            deleted_ids.add(key)

    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(['date', 'entry_id', 'item_key', 'name', 'grams', 'protein_g', 'kcal',
                     'sodium_mg', 'carbohydrate_g', 'fat_g', 'estimate_basis'])
    log = payload.get('log') or {}
    for date in sorted(log):
        for entry in proteinLogEntries(log[date], pantry_items):
            if entry.get('deleted_at') or float(entry.get('delete_count') or 0) > 0 or entry.get('id') in deleted_ids:
                continue
            key = entry.get('item_key')
            item = pantry_items.get(key) or {}
            snapshot = entry.get('recipe_snapshot') or {}
            ingredients = snapshot.get('ingredients')
            name = snapshot.get('name') or item.get('name') or entry.get('note') or key
            basis = 'pantry_item' if item else ''
            if ingredients:
                basis = 'logged_ingredients'
            elif not snapshot and isinstance(item.get('ingredients'), list):
                basis = 'current_recipe'

            amounts = []
            for field in ('sodium_mg_100g', 'carbohydrate_100g', 'fat_100g'):
                if basis == 'current_recipe':
                    amount = currentRecipeNutrientAmount(key, entry.get('grams'), pantry_items, field, [])
                else:
                    amount = pantryNutrientAmount(key, entry.get('grams'), ingredients, pantry_items, field)
                amounts.append('' if amount == None else format(amount, '.12g'))

            writer.writerow([date, entry.get('id'), key, name, entry.get('grams'), entry.get('protein_g'),
                             entry.get('kcal'), *amounts, basis])
    return output.getvalue()


def proteinMassEventTimestamp(event, date):
    timestamp = event.get('timestamp') or '00:00'
    if 'T' in timestamp:
        return timestamp
    return date + 'T' + timestamp[:5]


def proteinLoggingTimestamp(timestamp):
    match = re.match(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d)(?::(\d\d)(?:\.(\d+))?)?', timestamp)
    if not match:
        return ''
    minutes, seconds, fraction = match.groups()
    return minutes + ':' + (seconds or '00') + '.' + (fraction or '').ljust(3, '0')[:3]


def proteinMassEventSortKey(event, date):
    return proteinLoggingTimestamp(proteinMassEventTimestamp(event, date))


def proteinLoggingDays(payload):
    days = []
    deleted_ids = payload.get('deleted_mass_event_ids') or {}
    for date, events in sorted((payload.get('mass_events') or {}).items()):
        changes = [event for event in events or [] if (event.get('scale_data') or {}).get('key') == 'logging_day']
        day = proteinScaleRecords(activeProteinMassEvents(changes, deleted_ids)).get('logging_day')
        if isinstance(day, dict) and day.get('started_at'):
            days.append((date, day['started_at'], day.get('closed_at') or '', day.get('legacy_bedtime_before') or day['started_at']))
    return days


def proteinLoggingDateAfter(date, calendar_date):
    return max((datetime.fromisoformat(date) + timedelta(days=1)).date().isoformat(), calendar_date)


def proteinLoggingDate(timestamp, days):
    time = proteinLoggingTimestamp(timestamp)
    calendar_date = timestamp[:10]
    date = calendar_date
    previous_close = ''
    for day, started_at, closed_at, _ in days:
        if time < started_at or (time == started_at and time == previous_close):
            break
        date = day if not closed_at or time <= closed_at else proteinLoggingDateAfter(day, calendar_date)
        previous_close = closed_at
    return date


def currentProteinLoggingDate(days, now):
    if days and days[-1][1] <= proteinLoggingTimestamp(now.isoformat()):
        date, _, closed_at, _ = days[-1]
        return proteinLoggingDateAfter(date, now.date().isoformat()) if closed_at else date
    return (now - timedelta(hours=1)).date().isoformat()


def parseWaterIntakeCSV(text, source, session):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _.\-]{0,79}', source):
        raise ValueError('Supply a source name of up to 80 characters.')
    if not re.fullmatch(r'[A-Za-z0-9_.\-]{1,80}', session):
        raise ValueError('Supply a session_id using letters, digits, dots, underscores, or hyphens.')
    rows = csv.DictReader(io.StringIO(text.removeprefix('\ufeff'), newline=''), strict=True)
    fields = ('id', 'timestamp', 'water_ml')
    if not rows.fieldnames or len(rows.fieldnames) != len(fields) or set(rows.fieldnames) != set(fields):
        raise ValueError('Use CSV headers id, timestamp, water_ml.')
    events = []
    for row in rows:
        if None in row or None in row.values():
            raise ValueError(f'CSV line {rows.line_num} must have three fields.')
        sip_id = row['id']
        timestamp = row['timestamp']
        if not re.fullmatch(r'[A-Za-z0-9_.\-]{1,80}', sip_id):
            raise ValueError('Each sip requires a stable id.')
        if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)', timestamp):
            raise ValueError('Each sip requires an ISO timestamp with seconds and a timezone offset.')
        ml = float(row['water_ml'])
        if not 0 < ml < math.inf:
            raise ValueError('Each sip requires a positive water_ml number.')
        timestamp = datetime.fromisoformat(timestamp).astimezone(BODY_COMP_TIME_ZONE).isoformat(timespec='milliseconds')
        events.append({
            'id':'water-intake:' + source + ':' + sip_id, 'timestamp':timestamp, 'event_type':'water',
            'source':source, 'session_id':session, 'water_volume_ml':ml, 'mass_in_kg':ml/1000
        })
    if not events:
        raise ValueError('Supply at least one CSV row with sip data.')
    return events


def appendWaterIntake(events):
    key = 'protein-loadout:v1'
    storage_lock.acquire()
    try:
        data = readSharedStorageFile()
        payload = data.get(key) or {'foods':[]}
        if isinstance(payload, str):
            payload = parseStorageValue(payload)
        mass_events = payload.setdefault('mass_events', {})
        seen = {event['id'] for day in mass_events.values() for event in day if event.get('id')}
        seen.update((payload.get('deleted_mass_event_ids') or {}).keys())
        days = proteinLoggingDays(payload)
        now = datetime.now(BODY_COMP_TIME_ZONE)
        today = currentProteinLoggingDate(days, now)
        open_day = False
        added = 0
        for event in events:
            if event['id'] in seen:
                continue
            time = datetime.fromisoformat(event['timestamp'])
            date = proteinLoggingDate(event['timestamp'], days) if days else (time - timedelta(hours=1)).date().isoformat()
            if date == today:
                open_day = True
            mass_events.setdefault(date, []).append(event)
            seen.add(event['id'])
            added += 1
        latest = days[-1] if days else None
        if open_day and (not latest or latest[0] != today):
            started = today + 'T00:00:00.000'
            if latest and latest[2] and today == proteinLoggingDateAfter(latest[0], ''):
                started = latest[2]
            value = {'started_at':started, 'closed_at':''}
            if not latest:
                value['legacy_bedtime_before'] = proteinLoggingTimestamp(now.isoformat())
            mass_events[today].append({
                'id':'water-intake-day:' + today, 'timestamp':now.astimezone(timezone.utc).isoformat(timespec='milliseconds'),
                'event_type':'scale_record', 'scale_data':{'key':'logging_day', 'value':value}
            })
        if added:
            data[key] = payload
            writeSharedStorageFile(data)
        return added, len(events) - added
    finally:
        storage_lock.release()


def proteinScaleRecordsByDate(payload):
    records = {}
    deleted_ids = payload.get('deleted_mass_event_ids') or {}
    for date, events in (payload.get('mass_events') or {}).items():
        records[date] = proteinScaleRecords(activeProteinMassEvents(events or [], deleted_ids))
    return records


def legacyBedtimeDate(reading_id, timestamp, logged_context, records, days):
    if timestamp[11:13] >= '12' or (days and proteinLoggingTimestamp(timestamp) >= days[0][3]):
        return ''
    if scaleReadingLabels(reading_id, logged_context, records)[0] != 'night_reference' or records.get('reading:' + reading_id):
        return ''
    adjustment = records.get('evacuation') or {}
    protected = [scaleWeightReference(records), records.get('impedance_reference'), adjustment.get('before'), adjustment.get('after')]
    for key, snapshot in records.items():
        if key.startswith('link:'):
            protected.append(snapshot)
    for snapshot in protected:
        if snapshot and (snapshot['id'] == reading_id or any(member['id'] == reading_id for member in snapshot.get('readings') or [])):
            return ''
    return (datetime.fromisoformat(timestamp[:10]) - timedelta(days=1)).date().isoformat()


def carryLegacyBedtimeRecords(reading_id, group_id, source, records):
    keys = [prefix + reading_id for prefix in ('context:', 'group:', 'include:', 'clothing:')]
    keys.append('split:' + (source.get('group:' + reading_id) or group_id or ''))
    for key in keys:
        if key in source:
            records.setdefault(key, source[key])


def restoreWatchSteps(data, restored_steps):
    # A backup only fills dates Gadgetbridge no longer has; imported totals and the import status stay.
    steps = dict(data.get(WATCH_STEPS_KEY) or {})
    for date, count in restored_steps.items():
        steps.setdefault(date, count)
    data[WATCH_STEPS_KEY] = steps


def validWatchSteps(value):
    if not isinstance(value, dict):
        return False
    for date, steps in value.items():
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', date) or type(steps) != int or steps < 0:
            return False
    return True


def activeProteinMassEvents(events, deleted_ids):
    active = []
    for event in events:
        if event.get('deleted_at') or float(event.get('delete_count') or 0) > 0 or deleted_ids.get(event.get('id')):
            continue
        active.append(event)
    return active


def deletedProteinLogIds(payload):
    ids = set()
    for key, deleted in (payload.get('deleted_log_entry_ids') or {}).items():
        if deleted:
            ids.add(key)
    for key, record in (payload.get('deleted_log_entries') or {}).items():
        if record and record.get('date') and (record.get('entry') or {}).get('id'):
            ids.add(key)
    return ids


def proteinFoodWaterEvents(entries, deleted_ids):
    events = []
    for entry in entries:
        if entry.get('deleted_at') or float(entry.get('delete_count') or 0) > 0 or entry.get('id') in deleted_ids:
            continue
        snapshot = entry.get('recipe_snapshot') or {}
        for source in entry.get('water_sources') or []:
            ml = float(source.get('water_ml') or 0)
            if ml <= 0:
                continue
            name = source.get('name') or ''
            recipe = source.get('recipe_name')
            if not recipe and 'water_content' in snapshot:
                recipe = snapshot.get('name')
            if recipe and recipe != name:
                name = recipe if name.strip().lower() == 'water' else f'{name} ({recipe})'
            events.append({'event_type': 'water', 'timestamp': source.get('timestamp') or entry.get('timestamp'),
                           'water_volume_ml': ml, 'food_water': True, 'note': name,
                           'duration_minutes': source.get('duration_minutes')})
    return events


def appendProteinWaterMassDay(rows, date, events):
    labels = {'water': 'Water', 'checkpoint_weight': 'Checkpoint', 'pre_meal_weight': 'Pre meal',
              'post_meal_weight': 'Post meal', 'post_restroom_weight': 'Post latrine'}
    readings = []
    intakes = []
    drinks = []
    pre_meals = []
    events.sort(key=lambda event: proteinMassEventSortKey(event, date))
    for order, event in enumerate(events):
        kind = event.get('event_type')
        time = proteinMassEventSortKey(event, date)
        if kind == 'food_mass':
            mass = roundProteinExportNumber(float(event.get('mass_in_kg') or 0)*1000)/1000
            intakes.append((time, order, mass))
        elif kind == 'water':
            raw_ml = event.get('water_volume_ml')
            ml = float(raw_ml) if raw_ml != None and str(raw_ml).strip() else None
            if ml != None and not event.get('food_water') and not event.get('session_id'):
                ml = roundProteinExportNumber(ml)
            mass = float(event.get('mass_in_kg') or 0) if event.get('mass_in_kg') != None else (ml or 0)/1000
            drinks.append((time, mass))
            intakes.append((time, order, mass))
            if ml != None:
                readings.append((event, time, order, None, ml/1000))
        elif kind in labels and event.get('body_mass_kg') != None:
            mass = roundProteinExportNumber(float(event['body_mass_kg'] or 0)*100)/100
            readings.append((event, time, order, mass, None))

    for event, time, order, mass, _ in readings:
        kind = event['event_type']
        if kind == 'pre_meal_weight':
            pre_meals.append((time, mass))
        elif event.get('anchor_reset') and kind in ('checkpoint_weight', 'post_meal_weight'):
            pre_meals.clear()
        elif kind == 'post_meal_weight':
            cutoff = (datetime.fromisoformat(time) - timedelta(hours=4)).isoformat(timespec='milliseconds')
            for index in range(len(pre_meals) - 1, -1, -1):
                pre_time, pre_mass = pre_meals[index]
                if pre_time < cutoff:
                    break
                del pre_meals[index]
                water = sum((kg for t, kg in drinks if pre_time < t <= time), 0.0)
                intakes.append((time, order, mass - pre_mass - water))
                break

    # Use the same checkpoint interval as the browser.
    intakes.sort()
    previous = None
    for event, time, _, mass, water in readings:
        kind = event['event_type']
        if mass != None:
            if previous and kind == 'post_restroom_weight' and event.get('water_loss') != False:
                prev_time, prev_mass = previous
                intake = sum((kg for t, _, kg in intakes if prev_time < t <= time), 0.0)
                water = -(prev_mass + intake - mass)
            previous = (time, mass)
        water_kg = formatProteinExportNumber(water, 3) if water != None and not event.get('session_id') else water
        volume_ml = event.get('water_volume_ml') if kind == 'water' else ''
        if isinstance(volume_ml, float) and volume_ml.is_integer():
            volume_ml = int(volume_ml)
        row = [proteinMassEventTimestamp(event, date), formatProteinExportNumber(mass, 2) if mass != None else '',
               water_kg, labels[kind], event.get('note') or '', date, event.get('source') or '',
               event.get('session_id') or '', volume_ml, event.get('duration_minutes')]
        rows.append((time, row))


def proteinWaterMassRowTime(record):
    return record[0]


def buildProteinWaterMassCSV(payload):
    log = payload.get('log') or {}
    mass_events = payload.get('mass_events') or {}
    deleted_log_ids = deletedProteinLogIds(payload)
    deleted_mass_ids = payload.get('deleted_mass_event_ids') or {}
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(['timestamp', 'body_mass_kg', 'water_delta_kg', 'event', 'note', 'date', 'source', 'session_id', 'water_ml', 'duration_minutes'])
    rows = []
    for date in sorted(log.keys() | mass_events.keys()):
        events = activeProteinMassEvents(mass_events.get(date) or [], deleted_mass_ids)
        entries = log.get(date)
        if isinstance(entries, list):
            events.extend(proteinFoodWaterEvents(entries, deleted_log_ids))
        appendProteinWaterMassDay(rows, date, events)
    # A logging day may include events after midnight. Sort the completed rows, not the day buckets.
    rows.sort(key=proteinWaterMassRowTime)
    for _, row in rows:
        writer.writerow(row)
    return output.getvalue()


def buildProteinBodyweightKcalCSV(payload, watch_steps):
    now = datetime.now(BODY_COMP_TIME_ZONE)
    today = currentProteinLoggingDate(proteinLoggingDays(payload), now)
    bodyweights = payload.get('bodyweight_by_date') or {}
    log = payload.get('log') or {}
    mass_events = payload.get('mass_events') or {}
    daily_activity = payload.get('daily_activity') or {}
    pantry_items = {}
    for item in payload.get('scoop_items') or []:
        pantry_items.setdefault(item['key'], item)

    deleted_log_ids = deletedProteinLogIds(payload)
    deleted_mass_ids = payload.get('deleted_mass_event_ids') or {}

    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(['date', 'body_mass_kg', 'daily_kcal', 'water_in_kg', 'mass_in_kg', 'steps', 'ebike_minutes', 'ebike_km'])

    dates = bodyweights.keys() | log.keys() | mass_events.keys() | daily_activity.keys() | watch_steps.keys() | {today}
    for date in sorted(dates):
        bodyweight_kg = bodyweights.get(date)
        if bodyweight_kg != None:
            bodyweight_kg = float(bodyweight_kg or 0)

        events = activeProteinMassEvents(mass_events.get(date) or [], deleted_mass_ids)
        records = proteinScaleRecords(events)
        evacuation = scaleEvacuationResult(records)
        if evacuation:
            adjusted_kg = evacuation['adjusted_grams']/1000
            if bodyweight_kg == None or adjusted_kg < bodyweight_kg:
                bodyweight_kg = adjusted_kg

        kcal = 0.0
        has_kcal = False
        pantry_grams = 0.0
        for entry in proteinLogEntries(log.get(date) or [], pantry_items):
            if entry.get('deleted_at') or float(entry.get('delete_count') or 0) > 0 or entry.get('id') in deleted_log_ids:
                continue
            if entry.get('kcal') != None:
                kcal += float(entry['kcal'] or 0)
                has_kcal = True
            grams = entry.get('grams')
            if grams != None:
                pantry_grams += float(grams or 0)
            elif entry.get('recipe_snapshot'):
                pantry_grams += knownIngredientGrams(entry['recipe_snapshot'])

            for source in entry.get('water_sources') or []:
                volume_ml = float(source.get('water_ml') or 0)
                if volume_ml > 0:
                    events.append({
                        'event_type': 'water', 'timestamp': source.get('timestamp'),
                        'water_volume_ml': volume_ml, 'mass_in_kg': 0, 'food_water': True
                    })

        pantry_kg = pantry_grams/1000
        water_in_ml = 0.0
        water_kg = 0.0
        food_water_kg = 0.0
        manual_food_kg = 0.0
        events.sort(key=lambda event: proteinMassEventSortKey(event, date))
        for event in events:
            event_type = event.get('event_type')
            if event_type == 'water':
                volume_ml = float(event.get('water_volume_ml') or 0)
                if event.get('food_water'):
                    food_water_kg += volume_ml/1000
                elif not event.get('session_id'):
                    volume_ml = roundProteinExportNumber(volume_ml)
                mass_kg = event.get('mass_in_kg')
                mass_kg = volume_ml/1000 if mass_kg == None else float(mass_kg or 0)
                water_kg += mass_kg
                water_in_ml += volume_ml or roundProteinExportNumber(mass_kg*1000)
            elif event_type == 'food_mass':
                manual_food_kg += roundProteinExportNumber(float(event.get('mass_in_kg') or 0)*1000)/1000
            elif event_type in ('checkpoint_weight', 'pre_meal_weight', 'post_meal_weight', 'post_restroom_weight'):
                weight_kg = event.get('body_mass_kg')
                if weight_kg != None:
                    weight_kg = roundProteinExportNumber(float(weight_kg or 0)*100)/100
                    if bodyweight_kg == None or weight_kg < bodyweight_kg:
                        bodyweight_kg = weight_kg

        if date == today:
            reference = scaleWeightReference(records)
            if reference:
                reference_grams = evacuation['adjusted_grams'] if evacuation else scaleAdjustedGrams(reference, records)
                bodyweight_kg = reference_grams/1000

        activity = daily_activity.get(date) or {}
        steps = float(activity.get('steps') or 0)
        if steps > 0 or activity.get('steps_entered'):
            steps = roundProteinExportNumber(steps)
        else:
            steps = watch_steps.get(date)
        ebike_minutes = roundProteinExportNumber(float(activity.get('ebike_minutes') or 0))
        ebike_km = roundProteinExportNumber(float(activity.get('ebike_km') or 0)*100)/100
        # Paired meal deltas only affect row inclusion, and those days already have a weigh-in.
        total_mass_g = roundProteinExportNumber((water_kg + manual_food_kg + pantry_kg)*1000)
        if date != today and bodyweight_kg == None and kcal <= 0 and steps == None and not (water_in_ml or total_mass_g or ebike_minutes or ebike_km):
            continue

        water_kg += food_water_kg
        pantry_kg -= food_water_kg
        writer.writerow([
            date,
            formatProteinExportNumber(bodyweight_kg, 2) if bodyweight_kg != None else '',
            formatProteinExportNumber(kcal, 0) if date != today or has_kcal else '',
            formatProteinExportNumber(water_kg, 3) if water_kg else '',
            formatProteinExportNumber(pantry_kg, 3) if pantry_kg else '',
            steps if steps != None else '',
            ebike_minutes if ebike_minutes or (date == today and activity.get('ebike_minutes_entered')) else '',
            formatProteinExportNumber(ebike_km, 2) if ebike_km else ''
        ])

    return output.getvalue()


def validScaleCsvRow(row):
    if not isinstance(row, list) or len(row) != 4 or not all(isinstance(cell, str) for cell in row):
        return False
    seconds, timestamp, weight, impedance = row
    return bool(
        re.fullmatch(r'[0-9]{1,11}', seconds)
        and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})', timestamp)
        and re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,6})?', weight)
        and re.fullmatch(r'[0-9]{0,6}', impedance)
    )


def validScaleFileRow(filename, row):
    if not validScaleCsvRow(row[:4]):
        return False
    if len(row) == 4:
        return True
    if filename != CS10E_STEP_ON_FILE or len(row) != len(cs10e_probe.STEP_ON_HEADER):
        return False
    if not all(isinstance(cell, str) for cell in row[4:]) or row[4] not in ('B1', 'B4', 'none'):
        return False
    ohms = row[5:-3]
    return not any(ohms) or all(re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,6})?', value) for value in ohms)


def readScaleCsv(path, filename):
    rows = []
    if not fileExists(path):
        return rows
    handle = open(path, 'r', encoding='utf-8', newline='')
    reader = csv.reader(handle)
    header = next(reader, None)
    if header and header[:4] == SCALE_CSV_HEADER:
        full_step_ons = filename == CS10E_STEP_ON_FILE and header == cs10e_probe.STEP_ON_HEADER
        for row in reader:
            if not full_step_ons or not any(row[4:]):
                row = row[:4]
            if validScaleFileRow(filename, row):
                rows.append(row)
    handle.close()
    return rows


def restoredScaleRoot():
    storage_dir = shared_storage_file.rpartition('/')[0] or '.'
    return storage_dir + '/restored-scale'


def scaleRowKey(row):
    return row[0], row[2], row[3]


def restoredScaleRows(snapshot, filename):
    generation = snapshot.get(SCALE_RESTORE_KEY)
    if not generation:
        return []
    return readScaleCsv(restoredScaleRoot() + '/' + generation + '/' + filename, filename)


def scaleRowsForFile(snapshot, filename):
    by_key = {}
    for row in restoredScaleRows(snapshot, filename) + readScaleCsv(scale_csv_directory + '/' + filename, filename):
        key = scaleRowKey(row)
        # Prefer live rows when both copies have the same amount of data.
        if len(row) >= len(by_key.get(key, [])):
            by_key[key] = row
    return by_key.values()


def scaleBackupRows(snapshot, filenames, full=False):
    rows = []
    for filename in filenames:
        for row in scaleRowsForFile(snapshot, filename):
            rows.append([filename] + (row if full else row[:4]))
    return rows


def validScaleRestores(restores):
    if not isinstance(restores, list):
        return False
    for restore in restores:
        if not isinstance(restore, dict) or restore.get('mode') not in ('merge', 'replace') or not isinstance(restore.get('rows'), list):
            return False
        for row in restore['rows']:
            if not isinstance(row, list) or not row or row[0] not in SCALE_CSV_FILES or not validScaleFileRow(row[0], row[1:]):
                return False
    return True


def saveRestoredScale(snapshot, restores):
    files = {}
    for filename in SCALE_CSV_FILES:
        files[filename] = {}
        for row in restoredScaleRows(snapshot, filename):
            files[filename][scaleRowKey(row)] = row
    for restore in restores:
        if restore['mode'] == 'replace':
            for filename in SCALE_CSV_FILES:
                files[filename].clear()
        for filename, *row in restore['rows']:
            key = scaleRowKey(row)
            if len(row) > len(files[filename].get(key, [])):
                files[filename][key] = row

    contents = {}
    for filename in SCALE_CSV_FILES:
        output = io.StringIO()
        writer = csv.writer(output, lineterminator='\n')
        rows = sorted(files[filename].values(), key=lambda row: (int(row[0]), row[2], row[3]))
        header = cs10e_probe.STEP_ON_HEADER if any(len(row) > 4 for row in rows) else SCALE_CSV_HEADER
        writer.writerow(header)
        for row in rows:
            writer.writerow(row + ['']*(len(header) - len(row)))
        contents[filename] = output.getvalue()
    generation = hashlib.sha256(json.dumps(contents).encode('utf-8')).hexdigest()
    root = restoredScaleRoot()
    destination = root + '/' + generation
    if not fileExists(destination):
        os.makedirs(root, mode=0o700, exist_ok=True)
        staging = tempfile.mkdtemp(prefix='.restore-', dir=root)
        for filename, contents_text in contents.items():
            writeTextFile(staging + '/' + filename, contents_text)
        os.rename(staging, destination)
    # Publish the complete set with the same shared-storage write as the restored app data.
    snapshot[SCALE_RESTORE_KEY] = generation


def readBluetoothWeighIns(snapshot):
    by_id = {}
    moved_records = {}
    payload = snapshot.get('protein-loadout:v1')
    if isinstance(payload, str):
        payload = parseStorageValue(payload)
    days = proteinLoggingDays(payload or {})
    day_records = proteinScaleRecordsByDate(payload or {})
    for filename, seconds, timestamp, weight, impedance, *details in scaleBackupRows(snapshot, SCALE_OWN_CSV_FILES, full=True):
        raw_weight_kg = float(weight)
        if raw_weight_kg < SCALE_MIN_WEIGHT_KG:
            continue
        scale = SCALE_OWN_CSV_FILES[filename]
        # Saved records refer to Etekcity readings by these ids, which predate the CS10E.
        reading_id = ('bluetooth' if scale == 'etekcity' else scale) + ':' + seconds + ':' + weight + ':' + impedance
        context = details[-3] if details else ''
        legacy_date = legacyBedtimeDate(reading_id, timestamp, context, day_records.get(timestamp[:10], {}), days)
        reading = {
            'id': reading_id,
            'date': legacy_date or proteinLoggingDate(timestamp, days), 'timestamp': timestamp, 'source': 'bluetooth', 'scale': scale,
            'raw_weight_kg': raw_weight_kg, 'impedance_ohms': int(impedance) if impedance else None
        }
        if details:
            ohms = details[1:-3]
            if any(ohms):
                reading['ohms'] = dict(zip(cs10e_probe.CHANNEL_NAMES, [float(value) for value in ohms]))
            if details[-3]:
                reading['context'] = details[-3]
        if legacy_date:
            records = moved_records.setdefault(legacy_date, day_records.get(legacy_date, {}).copy())
            carryLegacyBedtimeRecords(reading_id, '', day_records.get(timestamp[:10], {}), records)
        by_id[reading_id] = reading
    readings = sorted(by_id.values(), key=lambda reading: (reading['timestamp'], reading['id']))
    # Each scale's weigh-ins chain into groups on their own, so using both scales in turn still
    # groups each one's readings.
    for scale in set(SCALE_OWN_CSV_FILES.values()):
        batch = []
        for reading in readings:
            if reading['scale'] != scale:
                continue
            seconds = int(reading['id'].split(':')[1])
            if batch and (reading['date'] != batch[0]['date'] or seconds - last_seconds > SCALE_GROUP_SECONDS):
                markBluetoothGroup(batch)
                batch = []
            batch.append(reading)
            last_seconds = seconds
        markBluetoothGroup(batch)
    for reading in readings:
        date = reading['date']
        records = moved_records.get(date, day_records.get(date, {}))
        reading['ignored'] = scaleReadingIgnored(reading['id'], records, reading.get('suspected_reset'))
    return readings


def markBluetoothGroup(batch):
    if len(batch) < 2:
        return
    # The CS10E's weight snaps and swings by a few hundred grams, and only its impedances are used,
    # so its readings group by time alone; the site flags poor contacts instead.
    band_grams = math.inf if batch[0]['scale'] == 'cs10e' else SCALE_GROUP_GRAMS
    by_weight = sorted(batch, key=lambda reading: reading['raw_weight_kg'])
    lightest = roundProteinExportNumber(by_weight[0]['raw_weight_kg']*1000)
    accepted = []
    for reading in by_weight:
        grams = roundProteinExportNumber(reading['raw_weight_kg']*1000)
        if grams - lightest > band_grams:
            break
        accepted.append(reading)
    if len(accepted)*2 <= len(batch):
        return
    grouped = by_weight
    if len(accepted) < len(batch):
        heaviest_accepted = roundProteinExportNumber(accepted[-1]['raw_weight_kg']*1000)
        lightest_excluded = roundProteinExportNumber(by_weight[len(accepted)]['raw_weight_kg']*1000)
        if lightest_excluded - heaviest_accepted <= SCALE_GROUP_GRAMS:
            # A tight majority can form a mean even when the other readings do not look like resets.
            if len(accepted)*3 < len(batch)*2:
                return
            grouped = accepted
    for reading in grouped:
        reading['group_id'] = batch[0]['id']
        reading['suspected_reset'] = reading not in accepted


def scaleAdjustedGrams(reading, records):
    if reading['source'] == 'bluetooth_average':
        return reading['corrected_grams']
    default_clothing = 0 if reading['source'] == 'checkpoint' else SCALE_CLOTHING_GRAMS
    clothing_grams = records.get('clothing:' + reading['id'], default_clothing)
    return roundProteinExportNumber(reading['raw_weight_kg']*1000) - clothing_grams


def scaleReadingIgnored(reading_id, records, suspected_reset=False):
    included = records.get('include:' + reading_id)
    return bool(suspected_reset) if included == None else not included


def proteinScaleRecords(events):
    records = {}
    scale_events = [event for event in events if event.get('event_type') == 'scale_record']
    scale_events.sort(key=lambda event: (event.get('timestamp', ''), event.get('id', '')))
    for event in scale_events:
        data = event.get('scale_data') or {}
        if 'key' in data and 'value' in data:
            records[data['key']] = data['value']
    return records


def scaleWeightReference(records):
    adjustment = records.get('evacuation') or {}
    return records.get('reference', adjustment.get('reference'))


def scaleEvacuationResult(records):
    adjustment = records.get('evacuation')
    if not adjustment:
        return None
    reference = scaleWeightReference(records)
    if not reference:
        return None
    reference_grams = scaleAdjustedGrams(reference, records)
    delta_grams = scaleAdjustedGrams(adjustment['before'], records) - scaleAdjustedGrams(adjustment['after'], records)
    if not 0 < delta_grams < reference_grams:
        return None
    return {'delta_grams': delta_grams, 'adjusted_grams': reference_grams - delta_grams}


def weighInsForExport(readings, records, protected_ids, saved_means, raw):
    if raw:
        return [reading for reading in readings if reading['source'] != 'bluetooth_average']
    exported = []
    groups = {}
    saved_members = set()
    for group_id, mean in saved_means.items():
        if not records.get('split:' + group_id):
            saved_members.update(reading['id'] for reading in mean['readings'])
    for reading in readings:
        reading_id = reading['id']
        if reading['source'] != 'bluetooth' or reading_id in protected_ids:
            exported.append(reading)
            continue
        if reading_id in saved_members:
            continue
        if scaleReadingIgnored(reading_id, records, reading.get('suspected_reset')):
            continue
        group_id = records.get('group:' + reading_id) or reading.get('group_id')
        if group_id and group_id not in saved_means and not records.get('split:' + group_id):
            groups.setdefault(group_id, []).append(reading)
        else:
            exported.append(reading)
    for group_id, group in groups.items():
        if len(group) == 1:
            exported.append(group[0])
            continue
        raw_weight = sum(reading['raw_weight_kg'] for reading in group)/len(group)
        corrected_grams = sum(scaleAdjustedGrams(reading, records) for reading in group)/len(group)
        impedances = [reading['impedance_ohms'] for reading in group if reading['impedance_ohms'] != None]
        impedance = sum(impedances)/len(impedances) if impedances else None
        exported.append({
            'id': 'mean:' + group_id, 'timestamp': group[0]['timestamp'], 'source': 'bluetooth_average',
            'raw_weight_kg': raw_weight, 'corrected_grams': corrected_grams, 'impedance_ohms': impedance,
            'reading_count': len(group), 'impedance_count': len(impedances), 'scale': group[0].get('scale'),
            'readings': group
        })
    return exported


def weighInScale(reading):
    if reading['source'] not in ('bluetooth', 'bluetooth_average'):
        return ''
    # Readings and means saved before the scale field still name a CS10E in their ids
    # (manual groups don't, but they came later and carry the field).
    return reading.get('scale') or ('cs10e' if 'cs10e:' in reading['id'] else 'etekcity')


# Context labels say when a weigh-in was taken (night_reference: the last weigh-in before bed).
# A label picked on the protein site, even an empty one, replaces the one the CS10E logger wrote.
WORKOUT_SCALE_CONTEXTS = ('pre_workout', 'post_workout')


def scaleReadingLabels(reading_id, logged_context, records):
    context = records.get('context:' + reading_id, logged_context)
    if not isinstance(context, str):
        context = ''
    area = records.get('workout_area:' + reading_id, '') if context in WORKOUT_SCALE_CONTEXTS else ''
    if area not in ('upper_body', 'lower_body'):
        area = ''
    movements = records.get('workout_movements:' + reading_id, '') if context in WORKOUT_SCALE_CONTEXTS else ''
    session_type = ''
    if context in WORKOUT_SCALE_CONTEXTS and records.get('session_type:' + reading_id) == 'cardio':
        session_type = 'cardio'
    return context, area, movements if isinstance(movements, str) else '', session_type


def weighInLabels(reading, records):
    if reading['source'] in ('bluetooth', 'checkpoint'):
        return scaleReadingLabels(reading['id'], reading.get('context', ''), records)
    if reading['source'] != 'bluetooth_average':
        return '', '', '', ''
    # A mean shows its members' labels when they agree.
    labels = {scaleReadingLabels(member['id'], member.get('context', ''), records) for member in reading['readings']}
    if len(labels) == 1:
        return labels.pop()
    workout_labels = {label[:3] for label in labels}
    session_types = {label[3] for label in labels}
    context, area, movements = workout_labels.pop() if len(workout_labels) == 1 else ('mixed', '', '')
    session_type = session_types.pop() if len(session_types) == 1 else 'mixed'
    return context, area, movements, session_type


CS10E_SEGMENT_COLUMNS = {'RH': 'ra', 'LH': 'la', 'T': 'tr', 'RF': 'rl', 'LF': 'll'}


def cs10eImpedanceColumn(channel):
    # LH20 -> z_20k_la: the body comp artifact finds columns by these names.
    segment = channel.rstrip('0123456789')
    return 'z_' + channel[len(segment):] + 'k_' + CS10E_SEGMENT_COLUMNS[segment]


def buildCs10eImpedanceCSV(payload, snapshot):
    step_ons = [row for row in scaleRowsForFile(snapshot, CS10E_STEP_ON_FILE) if any(row[5:-3])]
    step_ons.sort(key=lambda row: int(row[0]))
    # Every reading in the day's impedance reference (picked on the protein site, one reading or a
    # group) is flagged; the artifact averages them like the site does.
    reference_ids_by_date = {}
    records_by_date = {}
    stored_records = proteinScaleRecordsByDate(payload)
    days = proteinLoggingDays(payload)
    reading_dates = {}
    for seconds, timestamp, weight, impedance, source, *details in step_ons:
        reading_id = 'cs10e:' + seconds + ':' + weight + ':' + impedance
        original = stored_records.get(timestamp[:10], {})
        legacy_date = legacyBedtimeDate(reading_id, timestamp, details[-3], original, days)
        date = legacy_date or proteinLoggingDate(timestamp, days)
        reading_dates[reading_id] = date
        records = records_by_date.setdefault(date, stored_records.get(date, {}).copy())
        if legacy_date:
            carryLegacyBedtimeRecords(reading_id, '', original, records)
    for date, records in records_by_date.items():
        reference = records.get('impedance_reference')
        members = (reference.get('readings') or [reference]) if reference else []
        reference_ids_by_date[date] = {reading['id'] for reading in members}
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    impedance_columns = [cs10eImpedanceColumn(channel) for channel in cs10e_probe.CHANNEL_NAMES]
    writer.writerow(['date', 'timestamp', 'source', 'weight_kg', 'daily_reference'] + impedance_columns
                    + ['context', 'notes', 'workout_area', 'workout_movements', 'session_type', 'ignored'])
    for row in step_ons:
        seconds, timestamp, weight, impedance, source, *details = row
        reading_id = 'cs10e:' + seconds + ':' + weight + ':' + impedance
        date = reading_dates[reading_id]
        records = records_by_date[date]
        ignored = float(weight) < SCALE_MIN_WEIGHT_KG or scaleReadingIgnored(reading_id, records)
        is_reference = reading_id in reference_ids_by_date[date] and not ignored
        ohms = [formatProteinExportNumber(value, 1) for value in details[:-3]]
        context, area, movements, session_type = scaleReadingLabels(reading_id, details[-3], records)
        writer.writerow([date, timestamp, source,
                         formatProteinExportNumber(weight, 2), int(is_reference)]
                        + ohms + [context, details[-2], area, movements, session_type, int(ignored)])
    return output.getvalue()


def buildProteinWeighInsCSV(payload, bluetooth, raw=False):
    readings_by_date = {}
    stored_records = proteinScaleRecordsByDate(payload)
    moved_records = {}
    days = proteinLoggingDays(payload)
    for reading in bluetooth:
        timestamp = reading['timestamp']
        original = stored_records.get(timestamp[:10], {})
        reading_id = reading['id']
        legacy_date = legacyBedtimeDate(reading_id, timestamp, reading.get('context', ''), original, days)
        date = legacy_date or proteinLoggingDate(timestamp, days)
        readings_by_date.setdefault(date, {})[reading_id] = reading
        if legacy_date:
            records = moved_records.setdefault(date, stored_records.get(date, {}).copy())
            carryLegacyBedtimeRecords(reading_id, reading.get('group_id'), original, records)
    events_by_date = payload.get('mass_events') or {}
    deleted_ids = payload.get('deleted_mass_event_ids') or {}
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(['date', 'timestamp', 'source', 'raw_weight_kg', 'corrected_weight_kg', 'impedance_ohms',
                     'daily_reference', 'reference_weight_kg', 'evacuation_delta_kg', 'adjusted_reference_kg',
                     'linked_checkpoint_id', 'reading_count', 'impedance_count', 'checkpoint_id', 'scale',
                     'context', 'workout_area', 'workout_movements', 'session_type', 'ignored'])
    for date in sorted(readings_by_date.keys() | events_by_date.keys()):
        readings = readings_by_date.get(date, {})
        events = activeProteinMassEvents(events_by_date.get(date) or [], deleted_ids)
        records = moved_records.get(date, stored_records.get(date, {}))
        for event in events:
            if event.get('event_type') in ('checkpoint_weight', 'pre_meal_weight', 'post_meal_weight', 'post_restroom_weight') and event.get('body_mass_kg'):
                reading_id = 'checkpoint:' + event['id']
                readings[reading_id] = {
                    'id': reading_id, 'date': date, 'timestamp': proteinMassEventTimestamp(event, date),
                    'source': 'checkpoint', 'raw_weight_kg': float(event['body_mass_kg']), 'impedance_ohms': None
                }
        for key, reading in records.items():
            if key.startswith('reading:'):
                readings[reading['id']] = reading
        adjustment = records.get('evacuation')
        reference = scaleWeightReference(records)
        reference_id = reference['id'] if reference else ''
        reference_weight = ''
        delta = ''
        adjusted = ''
        protected_ids = {reference_id}
        if reference:
            readings.setdefault(reference_id, reference)
            reference_weight = formatProteinExportNumber(scaleAdjustedGrams(reference, records)/1000, 3)
        # The CS10E impedance reference stays a separate row, like the weight reference.
        impedance_reference = records.get('impedance_reference')
        if impedance_reference:
            readings.setdefault(impedance_reference['id'], impedance_reference)
            protected_ids.add(impedance_reference['id'])
        if adjustment:
            for role in ('before', 'after'):
                reading = adjustment[role]
                readings.setdefault(reading['id'], reading)
                protected_ids.add(reading['id'])
            evacuation = scaleEvacuationResult(records)
            if evacuation:
                delta = formatProteinExportNumber(evacuation['delta_grams']/1000, 3)
                adjusted = formatProteinExportNumber(evacuation['adjusted_grams']/1000, 3)
        linked_checkpoints = {}
        for reading_id, reading in list(readings.items()):
            linked = records.get('link:' + reading_id)
            if linked and reading['source'] == 'checkpoint':
                readings.setdefault(linked['id'], linked)
                linked_checkpoints[linked['id']] = reading_id
        protected_ids.update(linked_checkpoints)
        saved_means = {}
        for reading in list(readings.values()):
            if reading['source'] != 'bluetooth_average':
                continue
            saved_means.setdefault(reading['group_id'], reading)
            for member in reading['readings']:
                readings.setdefault(member['id'], member)
                if reading['id'] in linked_checkpoints:
                    linked_checkpoints.setdefault(member['id'], linked_checkpoints[reading['id']])
        ordered_readings = sorted(readings.values(), key=lambda reading: (not reading['timestamp'], reading['timestamp'], reading['id']))
        exported = weighInsForExport(ordered_readings, records, protected_ids, saved_means, raw)
        exported.sort(key=lambda reading: (not reading['timestamp'], reading['timestamp'], reading['id']))
        for reading in exported:
            is_reference = reading['id'] == reference_id
            impedance = reading['impedance_ohms']
            is_mean = reading['source'] == 'bluetooth_average'
            checkpoint_id = reading['id'] if reading['source'] == 'checkpoint' else ''
            corrected_grams = reading['corrected_grams'] if is_mean else scaleAdjustedGrams(reading, records)
            corrected_weight = formatProteinExportNumber(corrected_grams/1000, 3)
            context, area, movements, session_type = weighInLabels(reading, records)
            ignored = reading['source'] == 'bluetooth' and scaleReadingIgnored(
                reading['id'], records, reading.get('suspected_reset'))
            writer.writerow([
                date, reading['timestamp'], reading['source'], formatProteinExportNumber(reading['raw_weight_kg'], 3),
                corrected_weight, formatProteinExportNumber(impedance, 1) if is_mean and impedance != None else impedance,
                int(is_reference),
                (reference_weight or corrected_weight) if is_reference else '',
                delta if is_reference else '', adjusted if is_reference else '', linked_checkpoints.get(reading['id'], ''),
                reading.get('reading_count', 1), reading.get('impedance_count', int(impedance != None)),
                checkpoint_id, weighInScale(reading), context, area, movements, session_type, int(ignored)
            ])
    return output.getvalue()


def validStorageKey(key):
    if not key:
        return False

    for ch in key:
        if ch.isalnum() or ch in '-_:./':
            continue
        return False

    return True


def requestHost(handler):
    host = handler.headers.get('Host', '')
    return host.split(':')[0].lower()


def proxyDashboard(handler, path):
    if handler.headers.get('X-Arboleaf-Control') != 'dashboard':
        return writeJsonText(handler, 403, {'error': 'Dashboard control header required.'})
    length = handler.headers.get('Content-Length', '')
    if not re.fullmatch(r'[0-9]{1,4}', length) or not 0 < int(length) <= 1024:
        return writeJsonText(handler, 400, {'error': 'Supply a request of up to 1024 bytes.'})
    if handler.headers.get_content_type() != 'application/json':
        return writeJsonText(handler, 415, {'error': 'Send a JSON request.'})
    host = os.environ.get('ARBOLEAF_DASHBOARD_HOST', '127.0.0.1')
    port = int(os.environ.get('ARBOLEAF_DASHBOARD_PORT', '8012'))
    body = handler.rfile.read(int(length))
    handler.desk_water_status_poll = body == b'{"action":"status","recording_only":true}'
    result = None
    with contextlib.closing(http.client.HTTPConnection(host, port, timeout=3)) as dashboard:
        with contextlib.suppress(OSError, http.client.HTTPException):
            dashboard.request('POST', path, body, {'X-Arboleaf-Control': 'dashboard', 'Content-Type': 'application/json'})
            response = dashboard.getresponse()
            result = response.read().decode('utf-8')
    if result == None:
        return writeJsonText(handler, 503, {'error': 'The Arboleaf dashboard is unreachable.'})
    return writePlainText(handler, response.status, result, 'application/json; charset=utf-8')


class WorkoutHandler(http.server.SimpleHTTPRequestHandler):
    def log_request(self, code='-', size='-'):
        if self.path == '/api/desk-water' and code == 200 and getattr(self, 'desk_water_status_poll', False):
            return
        http.server.SimpleHTTPRequestHandler.log_request(self, code, size)

    def end_headers(self):
        noCacheHeaders(self)
        http.server.SimpleHTTPRequestHandler.end_headers(self)

    def send_head(self):
        if 'restored-scale' in self.translate_path(self.path).split('/'):
            return self.send_error(404)
        return http.server.SimpleHTTPRequestHandler.send_head(self)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        host = requestHost(self)

        if path == '/' and host == 'protein.proovd.com':
            return writeHtml(self, './protein-loadout.html')

        if path == '/' or path == '/workout-recorder.html':
            return writeHtml(self, './workout-recorder.html')

        if path == '/protein-loadout.html':
            return writeHtml(self, './protein-loadout.html')

        if path == '/api/workout-data':
            text = readStorageFile(data_file)
            return writePlainText(self, 200, text, 'text/tab-separated-values; charset=utf-8')

        if path == '/api/workout-library':
            text = readStorageFile(library_file)
            return writePlainText(self, 200, text, 'text/tab-separated-values; charset=utf-8')

        if path == '/api/protein-pantry-nutrition.csv':
            snapshot = readSharedStorageSnapshot()
            payload = snapshot.get('protein-loadout:v1')
            if isinstance(payload, str):
                payload = parseStorageValue(payload)
            text = buildProteinPantryNutritionCSV(payload or {})
            return writePlainText(self, 200, text, 'text/plain; charset=utf-8')

        if path == '/api/protein-bodyweight-kcal.csv':
            snapshot = readSharedStorageSnapshot()
            payload = snapshot.get('protein-loadout:v1')
            if isinstance(payload, str):
                payload = parseStorageValue(payload)
            watch_steps = snapshot.get(WATCH_STEPS_KEY, {})
            if not validWatchSteps(watch_steps):
                watch_steps = {}
            text = buildProteinBodyweightKcalCSV(payload or {}, watch_steps)
            return writePlainText(self, 200, text, 'text/plain; charset=utf-8')

        if path == '/api/protein-water-mass.csv':
            snapshot = readSharedStorageSnapshot()
            payload = snapshot.get('protein-loadout:v1')
            if isinstance(payload, str):
                payload = parseStorageValue(payload)
            text = buildProteinWaterMassCSV(payload or {})
            return writePlainText(self, 200, text, 'text/plain; charset=utf-8')

        if path == '/api/body-comp-estimates/history':
            return writeJsonText(self, 200, bodyCompEstimateHistory(readSharedStorageSnapshot()))

        if path == '/api/protein-weigh-ins':
            snapshot = readSharedStorageSnapshot()
            revision = storageRevision(snapshot.get('protein-loadout:v1'))
            return writePolledJson(self, readBluetoothWeighIns(snapshot), [('X-Protein-Storage-Revision', revision)])

        if path == '/api/protein-scale-backup':
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return writeJsonText(self, 200, scaleBackupRows(readSharedStorageSnapshot(), SCALE_CSV_FILES, full=query.get('format') == ['full']))

        if path == '/api/cs10e-impedance.csv':
            snapshot = readSharedStorageSnapshot()
            payload = snapshot.get('protein-loadout:v1')
            if isinstance(payload, str):
                payload = parseStorageValue(payload)
            return writePlainText(self, 200, buildCs10eImpedanceCSV(payload or {}, snapshot), 'text/plain; charset=utf-8')

        if path == '/api/protein-weigh-ins.csv':
            snapshot = readSharedStorageSnapshot()
            payload = snapshot.get('protein-loadout:v1')
            if isinstance(payload, str):
                payload = parseStorageValue(payload)
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            text = buildProteinWeighInsCSV(payload or {}, readBluetoothWeighIns(snapshot), query.get('raw') == ['1'])
            return writePlainText(self, 200, text, 'text/plain; charset=utf-8')

        if path == '/api/storage':
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            key = query.get('key', [''])[0]
            if not validStorageKey(key):
                return writeJsonText(self, 400, {'error': 'invalid key'})

            snapshot = readSharedStorageSnapshot()
            stored_value = snapshot.get(key)
            value = storageResponseValue(stored_value)
            revision = storageRevision(stored_value)
            result = {'value': value, 'revision': revision}
            if key == 'protein-loadout:v1':
                result['scale_restore_supported'] = True
                result['watch_steps_restore_supported'] = True
                result['body_comp_restore_supported'] = True
            if key == WATCH_STEPS_KEY:
                result['watch_status'] = snapshot.get(WATCH_STEPS_STATUS_KEY)
            return writeJsonText(self, 200, result)

        return http.server.SimpleHTTPRequestHandler.do_GET(self)

    def do_PUT(self):
        path = urllib.parse.urlparse(self.path).path

        text = readRequestText(self)

        if path == '/api/workout-data':
            writeStorageFile(data_file, text)
            return writePlainText(self, 200, 'ok\n', 'text/plain; charset=utf-8')

        if path == '/api/workout-library':
            writeStorageFile(library_file, text)
            return writePlainText(self, 200, 'ok\n', 'text/plain; charset=utf-8')

        if path == '/api/storage':
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            key = query.get('key', [''])[0]
            if not validStorageKey(key):
                return writeJsonText(self, 400, {'error': 'invalid key'})

            expected_revision = self.headers.get('If-Match', '')
            if key == BODY_COMP_SNAPSHOTS_KEY:
                return writeJsonText(self, 405, {'error': 'model snapshots are read-only'})
            if key == WATCH_STEPS_STATUS_KEY:
                return writeJsonText(self, 405, {'error': 'watch steps status is read-only'})
            if key == SCALE_RESTORE_KEY:
                return writeJsonText(self, 405, {'error': 'restored scale location is read-only'})
            if key == 'protein-loadout:v1' and not expected_revision:
                return writeJsonText(self, 428, {'error': 'storage revision required'})

            new_value = parseStorageValue(text)
            scale_restores = []
            watch_steps_restore = {}
            body_comp_restore = None
            if key == 'protein-loadout:v1' and isinstance(new_value, dict):
                scale_restores = new_value.pop('scale_restores', [])
                if not validScaleRestores(scale_restores):
                    return writeJsonText(self, 400, {'error': 'invalid scale backup'})
                watch_steps_restore = new_value.pop('watch_steps_restore', {})
                if not validWatchSteps(watch_steps_restore):
                    return writeJsonText(self, 400, {'error': 'invalid watch steps backup'})
                body_comp_restore = new_value.pop('body_comp_restore', None)
                if body_comp_restore != None and not validBodyCompRestore(body_comp_restore):
                    return writeJsonText(self, 400, {'error': 'invalid desktop estimates backup'})
            if key == BODY_COMP_HISTORY_KEY and not validBodyCompDailyHistory(new_value):
                return writeJsonText(self, 400, {'error': 'invalid daily estimates'})
            if key == WATCH_STEPS_KEY and not validWatchSteps(new_value):
                return writeJsonText(self, 400, {'error': 'invalid watch steps'})
            backup_updated_at = ''
            if key == WATCH_STEPS_KEY:
                backup_updated_at = self.headers.get('X-Gadgetbridge-Updated-At', '')
                if backup_updated_at and not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00', backup_updated_at):
                    return writeJsonText(self, 400, {'error': 'invalid Gadgetbridge backup timestamp'})
            storage_lock.acquire()
            try:
                data = readSharedStorageFile()
                stored_value = data.get(key, None)
                current_revision = storageRevision(stored_value)

                if expected_revision and expected_revision != current_revision:
                    value = storageResponseValue(stored_value)
                    return writeJsonText(self, 409, {
                        'error': 'storage conflict',
                        'value': value,
                        'revision': current_revision
                    })

                if key == BODY_COMP_ESTIMATES_KEY or key == BODY_COMP_HISTORY_KEY:
                    history = bodyCompEstimateHistory(data)
                    if key == BODY_COMP_ESTIMATES_KEY:
                        addBodyCompSnapshot(history, new_value)
                    data[BODY_COMP_SNAPSHOTS_KEY] = history
                if backup_updated_at:
                    status = data.get(WATCH_STEPS_STATUS_KEY) or {}
                    previous_backup = status.get('gadgetbridge_updated_at', '')
                    if backup_updated_at < previous_backup:
                        return writeJsonText(self, 409, {'error': 'a newer Gadgetbridge backup was already imported'})
                    if backup_updated_at != previous_backup or new_value != stored_value:
                        data[WATCH_STEPS_STATUS_KEY] = {
                            'gadgetbridge_updated_at': backup_updated_at,
                            'steps_updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds')
                        }
                if scale_restores:
                    saveRestoredScale(data, scale_restores)
                if watch_steps_restore:
                    restoreWatchSteps(data, watch_steps_restore)
                if body_comp_restore:
                    restoreBodyComp(data, body_comp_restore)
                data[key] = new_value
                writeSharedStorageFile(data)
                new_revision = storageRevision(new_value)
            finally:
                storage_lock.release()
            return writeJsonText(self, 200, {'ok': True, 'revision': new_revision})

        return writePlainText(self, 404, 'not found\n', 'text/plain; charset=utf-8')

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        if url.path in ('/api/desk-water', '/api/containers'):
            return proxyDashboard(self, url.path)
        if url.path == '/api/water-intake':
            plain_text = 'text/plain; charset=utf-8'
            if self.headers.get_content_type() != 'text/csv':
                return writePlainText(self, 415, 'Send text/csv.\n', plain_text)
            query = urllib.parse.parse_qs(url.query, keep_blank_values=True)
            sources = query.get('source', [])
            sessions = query.get('session_id', ['default'])
            if len(sources) != 1 or len(sessions) != 1:
                return writePlainText(self, 400, 'Supply one source and optionally one session_id.\n', plain_text)
            length_text = self.headers.get('Content-Length', '')
            if not re.fullmatch(r'[0-9]{1,5}', length_text) or not 0 < int(length_text) <= 65536:
                return writePlainText(self, 400, 'Send a CSV body of up to 65536 bytes.\n', plain_text)
            try:
                text = readRequestText(self)
                events = parseWaterIntakeCSV(text, sources[0], sessions[0])
            except (csv.Error, OverflowError, ValueError) as error:
                return writePlainText(self, 400, f'{error}\n', plain_text)
            added, duplicates = appendWaterIntake(events)
            receipt = f'added,duplicates\r\n{added},{duplicates}\r\n'
            return writePlainText(self, 201 if added else 200, receipt, 'text/csv; charset=utf-8')
        return self.do_PUT()


data_file       = './data/workout-data.tsv'
library_file    = './data/workout-library.tsv'
shared_storage_file = './data/shared-storage.json'
storage_lock = threading.Lock()

def main():
    host = default_host
    port = default_port
    server = http.server.ThreadingHTTPServer((host, port), WorkoutHandler)
    print(f'serving http://{host}:{port}')
    server.serve_forever()


if __name__ == '__main__':
    main()
