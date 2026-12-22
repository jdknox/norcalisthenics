"""Run from the repo root with python3 tests/protein-bodyweight-kcal.py /path/to/chrome."""

import atexit
import csv
import http.client
import io
import json
import runpy
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


PATH = '/api/protein-bodyweight-kcal.csv'
HEADER = 'date,body_mass_kg,daily_kcal,water_in_kg,mass_in_kg,steps,ebike_minutes,ebike_km\n'
WATER_MASS_PATH = '/api/protein-water-mass.csv'
WATER_MASS_HEADER = 'timestamp,body_mass_kg,water_delta_kg,event,note,date,source,session_id,water_ml,duration_minutes\n'


def checkFullWaterMassExport(connection, storage, storage_path):
    start = datetime(2026, 10, 2)
    next_day_events = []
    for index in range(1004, -1, -1):
        next_day_events.append({'id': f'sip-{index}', 'event_type': 'water', 'water_volume_ml': 5,
                                'timestamp': (start + timedelta(seconds=index)).isoformat()})
    payload = {'mass_events': {
        '2026-10-01': [next_day_events.pop(0)],
        '2026-10-02': next_day_events
    }}
    storage['writeTextFile'](storage_path, json.dumps({'protein-loadout:v1': payload}))
    connection.request('GET', WATER_MASS_PATH)
    response = connection.getresponse()
    assert response.status == 200
    rows = list(csv.DictReader(io.StringIO(response.read().decode())))
    expected = [(start + timedelta(seconds=index)).isoformat() for index in range(1005)]
    assert [row['timestamp'] for row in rows] == expected
    assert rows[-1]['date'] == '2026-10-01'


def checkWaterIntake(connection, browser, session, evaluate, waitFor):
    storage_path = '/api/storage?key=protein-loadout%3Av1'
    connection.request('GET', storage_path)
    stored = json.load(connection.getresponse())
    payload = json.loads(stored['value'])
    date = '2026-10-09'
    payload['mass_events'][date] = [{
        'id':'desk-day', 'event_type':'scale_record', 'timestamp':'2026-10-10T08:00:00Z',
        'scale_data':{'key':'logging_day', 'value':{
            'started_at':date + 'T00:00:00.000', 'closed_at':'2026-10-10T02:00:00.000'}}
    }, {
        'id':'desk-checkpoint', 'event_type':'checkpoint_weight', 'timestamp':'2026-10-10T00:00:00',
        'body_mass_kg':80
    }]
    connection.request('POST', storage_path, json.dumps(payload), {'If-Match':stored['revision']})
    response = connection.getresponse()
    assert response.status == 200
    before_intake = json.load(response)
    assert before_intake['ok']
    intake_path = '/api/water-intake?source=Desk%20water&session_id=desk'
    connection.request('POST', intake_path, '{}', {'Content-Type':'application/json'})
    response = connection.getresponse()
    assert response.status == 415 and response.read() == b'Send text/csv.\n'
    csv_headers = {'Content-Type':'text/csv; charset=utf-8'}
    csv_header = 'id,timestamp,water_ml\r\n'
    csv_body = (csv_header +
                '"first",2026-10-10T05:55:00.125Z,12.125\r\n'
                'second,2026-10-10T01:40:00-06:00,3.75\r\n'
                'third,2026-10-10T02:05:00-06:00,4\r\n')
    connection.request('POST', '/api/water-intake', csv_body, csv_headers)
    response = connection.getresponse()
    assert response.status == 400 and b'Supply one source' in response.read()
    bad_csv_bodies = (
        csv_header,
        csv_body + 'broken,2026-10-10T02:05:00-06:00,not-a-number\r\n',
        csv_body + '"unclosed',
        csv_body + 'broken,2026-10-10T02:05:00-06:00,5,extra\r\n'
    )
    for body in bad_csv_bodies:
        connection.request('POST', intake_path, body, csv_headers)
        response = connection.getresponse()
        assert response.status == 400 and response.headers.get_content_type() == 'text/plain' and response.read()
    for status, receipt in ((201, b'added,duplicates\r\n3,0\r\n'), (200, b'added,duplicates\r\n0,3\r\n')):
        connection.request('POST', intake_path, csv_body, csv_headers)
        response = connection.getresponse()
        assert response.status == status and response.headers.get_content_type() == 'text/csv' and response.read() == receipt
    connection.request('POST', storage_path, json.dumps(payload), {'If-Match':before_intake['revision']})
    response = connection.getresponse()
    assert response.status == 409 and json.load(response)['error'] == 'storage conflict'
    connection.request('GET', WATER_MASS_PATH)
    text = connection.getresponse().read().decode()
    sips = [r for r in csv.DictReader(io.StringIO(text)) if r['session_id'] == 'desk']
    assert [(r['date'], r['timestamp'], float(r['water_ml'])) for r in sips] == [
        ('2026-10-09', '2026-10-09T23:55:00.125-06:00', 12.125),
        ('2026-10-09', '2026-10-10T01:40:00.000-06:00', 3.75),
        ('2026-10-10', '2026-10-10T02:05:00.000-06:00', 4)
    ], sips
    assert all(r['source'] == 'Desk water' for r in sips)
    evaluate(browser, session, '''g_view_date = '2026-10-09';
      document.querySelector('[data-tab="mass"]').click();''')
    waitFor(browser, session, 'document.querySelector("[data-water-session]") && !g_load_in_flight')
    assert evaluate(browser, session, '''document.querySelector('.mass-desk-water-subtotal').textContent == '(16 mL desk)' &&
      document.querySelector('.mass-summary-top .val.water').textContent.trim() == '16 mL' &&
      !document.querySelector('.mass-desk-flasks') && (g_desk_water_full_ml = 740, render(),
        document.querySelector('.mass-desk-flasks').textContent == '0.02 flasks') ''')
    assert evaluate(browser, session, '''(() => {
      let groups = document.querySelectorAll('[data-water-session]');
      let group = groups[0];
      let events = massEventsForDate(g_view_date).filter(event => event.session_id == 'desk');
      let backup = parseBackupTSV(buildBackupTSV().text);
      return groups.length == 2 && group.children.length == 1 && groups[1].children.length == 1 &&
        group.textContent.includes('Desk water') && group.textContent.includes('1 sip') &&
        group.textContent.includes('+12 mL') && groups[1].textContent.includes('+4 mL') &&
        group.nextElementSibling.classList.contains('scale-log-row') && groups[1].previousElementSibling == group.nextElementSibling &&
        events[0].water_volume_ml == 12.125 && computeMassLedger(g_view_date).totals.water_in_ml == 15.875 &&
        backup.ok && backup.payload.mass_events[g_view_date].some(event => event.source == 'Desk water' && event.water_volume_ml == 12.125);
    })()''')
    evaluate(browser, session, 'document.querySelectorAll("[data-water-session] summary")[1].click();')
    waitFor(browser, session, 'document.querySelectorAll("[data-water-session]")[1].children.length == 2')
    assert evaluate(browser, session, '''(() => {
      let groups = document.querySelectorAll('[data-water-session]');
      return groups[0].children.length == 1 && groups[1].textContent.includes('+3.75 mL') &&
        !groups[1].textContent.includes('+12.125 mL');
    })()''')
    assert evaluate(browser, session, '''(() => {
      let id = document.querySelectorAll('[data-water-session]')[1].id;
      let events = g_mass_events[g_view_date];
      events.push(
        {id:'hidden-context', event_type:'scale_record', timestamp:'2026-10-10T01:42:00',
         scale_data:{key:'context:missing', value:''}},
        {id:'following-sip', event_type:'water', timestamp:'2026-10-10T01:50:00',
         source:'Desk water', session_id:'desk', water_volume_ml:8},
        {id:'manual-water', event_type:'water', timestamp:'2026-10-09T20:00:00', water_volume_ml:250},
        {id:'deleted-sip', event_type:'water', timestamp:'2026-10-09T19:00:00',
         source:'Desk water', session_id:'desk', water_volume_ml:60, delete_count:1}
      );
      render();
      let group = document.getElementById(id);
      return document.querySelectorAll('[data-water-session]').length == 2 &&
        group.open && group.children.length == 3 && group.textContent.includes('2 sips') &&
        group.textContent.includes('+3.75 mL') && group.textContent.includes('+8 mL') &&
        document.querySelector('.mass-desk-water-subtotal').textContent == '(24 mL desk)' &&
        document.querySelector('.mass-summary-top .val.water').textContent.trim() == '274 mL';
    })()''')
    evaluate(browser, session, 'g_view_date = todayISO(); render();')
    timestamp = datetime.now(ZoneInfo('America/Mexico_City')).isoformat(timespec='milliseconds')
    csv_body = csv_header + f'current,{timestamp},5.25\r\n'
    connection.request('POST', '/api/water-intake?source=Desk%20water', csv_body, csv_headers)
    response = connection.getresponse()
    assert response.status == 201 and response.read() == b'added,duplicates\r\n1,0\r\n'
    waitFor(browser, session, 'document.querySelector("[data-water-session]")?.textContent.includes("Ongoing")')
    assert evaluate(browser, session, '''massEventsForDate(g_view_date).some(event =>
      event.id == 'water-intake:Desk water:current' && event.session_id == 'default')''')
    connection.request('GET', storage_path)
    stored = json.load(connection.getresponse())
    payload = json.loads(stored['value'])
    date = evaluate(browser, session, 'g_view_date')
    payload['mass_events'][date].append({
        'id':'remote-checkpoint', 'event_type':'checkpoint_weight', 'timestamp':timestamp, 'body_mass_kg':78.42
    })
    connection.request('POST', storage_path, json.dumps(payload), {'If-Match':stored['revision']})
    response = connection.getresponse()
    assert response.status == 200 and json.load(response)['ok']
    waitFor(browser, session, 'document.querySelector("#mass-event-log").textContent.includes("78.42")')


def main(chrome):
    harness = runpy.run_path('tests/protein-offline-cache.py')
    cdp = harness['cdp']
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    fixture = tempfile.TemporaryDirectory(prefix='protein-csv-test-')
    atexit.register(fixture.cleanup)
    server, port = harness['startServer'](0, fixture.name)
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    today = (datetime.now(ZoneInfo('America/Mexico_City')) - timedelta(hours=1)).date().isoformat()
    connection.request('GET', PATH)
    assert connection.getresponse().read().decode() == HEADER + today + ',,,,,,,\n'
    connection.request('GET', WATER_MASS_PATH)
    assert connection.getresponse().read().decode() == WATER_MASS_HEADER

    payload = {
        'foods': [],
        'scoop_items': [{'key': 'legacy', 'name': 'Legacy', 'scoop_g': 60, 'kcal': 23.25}],
        'bodyweight_by_date': {'2026-10-01': 82, '2026-10-03': 80.5, today: 77.5},
        'log': {
            '2026-10-01': [
                {'id': 'recipe', 'item_key': 'recipe', 'kcal': 100.5,
                 'recipe_snapshot': {'ingredients': [{'grams': 200}, {'ingredients': [{'grams': 50}]}]},
                 'water_sources': [{'timestamp': '2026-10-01T09:00', 'name': 'Water', 'recipe_name': 'Soup', 'water_ml': 50},
                                   {'timestamp': '2026-10-01T09:00', 'name': 'Juice, lime', 'recipe_name': 'Soup', 'water_ml': 25}]},
                {'id': 'deleted-log', 'item_key': 'legacy', 'kcal': 200, 'grams': 100, 'delete_count': 1,
                 'water_sources': [{'water_ml': 500}]}
            ],
            '2026-10-02': [{'id': 'yogurt', 'grams': 100, 'water_sources': [
                {'timestamp': '2026-10-02T08:30', 'name': 'Yogurt', 'water_ml': 85, 'duration_minutes': 30}
            ]}],
            '2026-10-05': {'legacy': 2},
            today: [{'id': 'deleted-today', 'item_key': 'legacy', 'kcal': 200, 'delete_count': 1}]
        },
        'mass_events': {
            '2026-10-01': [
                {'id': 'first', 'event_type': 'checkpoint_weight', 'body_mass_kg': 81},
                {'id': 'drink', 'event_type': 'water', 'water_volume_ml': 500},
                {'id': 'extra', 'event_type': 'food_mass', 'mass_in_kg': 0.125},
                {'id': 'missing-drink', 'event_type': 'water', 'timestamp': '2026-10-01T10:00'},
                {'id': 'last', 'event_type': 'post_meal_weight', 'body_mass_kg': 83},
                {'id': 'deleted-weight', 'event_type': 'post_restroom_weight', 'body_mass_kg': 70, 'deleted_at': '2026-10-01'},
                {'id': 'legacy-deleted', 'event_type': 'checkpoint_weight', 'body_mass_kg': 60}
            ],
            '2026-10-02': [
                {'id': 'pre', 'event_type': 'pre_meal_weight', 'body_mass_kg': 82, 'timestamp': '2026-10-02T08:00'},
                {'id': 'post', 'event_type': 'post_restroom_weight', 'body_mass_kg': 81.25, 'timestamp': '2026-10-02T09:00'},
                {'id': 'adjustment', 'event_type': 'scale_record', 'timestamp': '2026-10-02T19:15:00Z',
                 'scale_data': {'key': 'evacuation', 'value': {
                     'reference': {'id': 'checkpoint:pre', 'source': 'checkpoint', 'raw_weight_kg': 82,
                                   'date': '2026-10-02', 'timestamp': '2026-10-02T08:00', 'impedance_ohms': None},
                     'before': {'id': 'manual:before', 'source': 'manual', 'raw_weight_kg': 81.5,
                                'date': '2026-10-02', 'timestamp': '2026-10-02T13:00', 'impedance_ohms': None},
                     'after': {'id': 'manual:after', 'source': 'manual', 'raw_weight_kg': 80.2,
                               'date': '2026-10-02', 'timestamp': '2026-10-02T13:07', 'impedance_ohms': None}
                 }}}
            ],
            '2026-10-03': [{'id': 'higher', 'event_type': 'checkpoint_weight', 'body_mass_kg': 81}],
            '2026-10-06': [{'id': 'removed', 'event_type': 'checkpoint_weight', 'body_mass_kg': 79, 'delete_count': 1}],
            today: [{'id': 'today-reference', 'event_type': 'scale_record', 'timestamp': today + 'T15:00:00Z',
                     'scale_data': {'key': 'reference', 'value': {
                         'id': 'bluetooth:today', 'source': 'bluetooth', 'date': today,
                         'timestamp': today + 'T08:00:00-06:00', 'raw_weight_kg': 78.4
                     }}}]
        },
        'deleted_mass_event_ids': {'legacy-deleted': True},
        'daily_activity': {
            '2026-10-04': {'steps': 123.5, 'ebike_minutes': 8.5, 'ebike_km': 2.125},
            '2026-10-08': {'steps': 0, 'steps_entered': True}
        }
    }
    storage = runpy.run_path('shared-server.py')
    checkFullWaterMassExport(connection, storage, fixture.name + '/storage.json')
    state = json.dumps({'protein-loadout:v1': json.dumps(payload), 'other-key': {'log': {}}})
    storage['writeTextFile'](fixture.name + '/storage.json', state)
    watch_steps = {'2026-10-01': 8780, '2026-10-04': 9000, '2026-10-07': 100, '2026-10-08': 200}
    watch_path = '/api/storage?key=watch-steps%3Av1'
    for backup_timestamp in ['2026-10-07T22:15:00+00:00', '2026-10-08T22:15:00+00:00']:
        connection.request('POST', watch_path, json.dumps(watch_steps), {'X-Gadgetbridge-Updated-At': backup_timestamp})
        response = connection.getresponse()
        assert response.status == 200
        response.read()
    connection.request('GET', watch_path)
    watch_status = json.load(connection.getresponse())['watch_status']
    assert watch_status['gadgetbridge_updated_at'] == '2026-10-08T22:15:00+00:00'
    assert watch_status['steps_updated_at']
    expected = HEADER + (
        '2026-10-01,81.00,101,0.575,0.175,8780,,\n'
        '2026-10-02,80.70,0,0.085,0.015,,,\n'
        '2026-10-03,80.50,0,,,,,\n'
        '2026-10-04,,0,,,124,9,2.13\n'
        '2026-10-05,,47,,0.120,,,\n'
        '2026-10-07,,0,,,100,,\n'
        '2026-10-08,,0,,,0,,\n'
        f'{today},78.25,,,,,,\n'
    )
    connection.request('GET', PATH)
    response = connection.getresponse()
    assert response.status == 200 and response.getheader('Content-Type') == 'text/plain; charset=utf-8'
    assert response.getheader('Content-Disposition') == None
    assert 'no-store' in response.getheader('Cache-Control')
    assert response.read().decode() == expected
    expected_water_mass = WATER_MASS_HEADER + (
        '2026-10-01T00:00,81.00,,Checkpoint,,2026-10-01,,,,\n'
        '2026-10-01T00:00,,0.500,Water,,2026-10-01,,,500,\n'
        '2026-10-01T00:00,83.00,,Post meal,,2026-10-01,,,,\n'
        '2026-10-01T09:00,,0.050,Water,Soup,2026-10-01,,,50,\n'
        '2026-10-01T09:00,,0.025,Water,"Juice, lime (Soup)",2026-10-01,,,25,\n'
        '2026-10-02T08:00,82.00,,Pre meal,,2026-10-02,,,,\n'
        '2026-10-02T08:30,,0.085,Water,Yogurt,2026-10-02,,,85,30\n'
        '2026-10-02T09:00,81.25,-0.835,Post latrine,,2026-10-02,,,,\n'
        '2026-10-03T00:00,81.00,,Checkpoint,,2026-10-03,,,,\n'
    )
    connection.request('GET', WATER_MASS_PATH)
    response = connection.getresponse()
    assert response.status == 200 and response.getheader('Content-Type') == 'text/plain; charset=utf-8'
    assert 'no-store' in response.getheader('Cache-Control')
    assert response.read().decode() == expected_water_mass
    connection.request('PUT', PATH, '{}')
    response = connection.getresponse()
    assert response.status == 404
    response.read()
    connection.close()
    saved = json.loads(storage['readTextFile'](fixture.name + '/storage.json'))
    assert saved['protein-loadout:v1'] == json.dumps(payload)
    assert saved['watch-steps:v1'] == watch_steps
    logged_today = json.loads(json.dumps(payload))
    logged_today['log'][today].append({'id': 'zero-kcal', 'item_key': 'legacy', 'kcal': 0})
    logged_today['daily_activity'][today] = {'steps': 0, 'steps_entered': True, 'ebike_minutes_entered': True}
    assert storage['buildProteinBodyweightKcalCSV'](logged_today, watch_steps).splitlines()[-1] == f'{today},78.25,0,,,0,0,'

    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = cdp(browser, 'Target.createTarget', {'url': 'about:blank'})['result']['targetId']
    session = cdp(browser, 'Target.attachToTarget', {'targetId': target, 'flatten': True})['result']['sessionId']
    timezone_override = cdp(browser, 'Emulation.setTimezoneOverride', {'timezoneId': 'America/Mexico_City'}, session)
    assert 'error' not in timezone_override, timezone_override
    cdp(browser, 'Page.navigate', {'url': f'http://127.0.0.1:{port}/protein-loadout.html'}, session)
    waitFor(browser, session, 'navigator.serviceWorker.controller && !g_load_in_flight && !g_sync_in_flight && g_watch_steps["2026-10-01"] == 8780')
    assert evaluate(browser, session, 'buildBodyweightKcalCSV()') == expected
    assert evaluate(browser, session, 'buildMassEventsCSV()') == expected_water_mass
    assert evaluate(browser, session, r'''(() => {
      let today = todayISO();
      let entries = g_log[today];
      let activity = g_daily_activity[today];
      g_log[today] = [...entries, {id:'zero-kcal', item_key:'legacy', kcal:0}];
      g_daily_activity[today] = {steps:0, steps_entered:true, ebike_minutes_entered:true};
      let row = buildBodyweightKcalCSV().trimEnd().split('\n').at(-1);
      g_log[today] = entries;
      if (activity) g_daily_activity[today] = activity;
      else delete g_daily_activity[today];
      return row == today + ',78.25,0,,,0,0,';
    })()''')
    assert evaluate(browser, session, r'''document.querySelector('[data-tab="trends"]').click();
      let watch_dates = document.querySelectorAll('#watch-steps-status dd');
      let offset = watch_dates[0].querySelector('.watch-time-zone');
      document.querySelector('#trends-estimates').nextElementSibling.id == 'watch-steps-status' &&
      watch_dates[0].innerText.startsWith('2026-10-08\n16:15:00-06:00\n') &&
      /^\d{4}-\d{2}-\d{2}\n\d{2}:\d{2}:\d{2}-06:00\n/.test(watch_dates[1].innerText) &&
      getComputedStyle(watch_dates[1]).whiteSpace == 'pre-line' &&
      offset.textContent == '-06:00' &&
      getComputedStyle(offset).color == getComputedStyle(watch_dates[0].previousElementSibling).color &&
      watch_dates[1].innerText.split('\n').length == 3;''')
    assert evaluate(browser, session, r'''let as_of = Date.parse('2026-10-08T22:15:00+00:00');
      let timestamp = document.createElement('div');
      timestamp.innerHTML = watchTimestampText('2026-10-08T22:10:00+00:00', as_of);
      if (timestamp.textContent != '2026-10-08\n16:10:00-06:00\n5 minutes ago') throw Error('relative minutes');
      timestamp.innerHTML = watchTimestampText('2026-10-08T20:15:00+00:00', as_of);
      timestamp.textContent == '2026-10-08\n14:15:00-06:00\n2 hours ago';''')
    assert evaluate(browser, session, '''g_view_date = '2026-10-01';
      document.querySelector('[data-tab="mass"]').click();
      document.querySelector('[data-dailyactivity="steps"]').placeholder == '8780' &&
      document.querySelector('[data-dailyactivity-summary="steps"]').textContent == '8780';''')
    assert evaluate(browser, session, '''let match_icon = document.querySelector('.watch-steps-match');
      let summary = document.querySelector('[data-dailyactivity-summary="steps"]');
      getComputedStyle(match_icon).display == 'inline-block' &&
      getComputedStyle(document.querySelector('.watch-steps-count')).display == 'none' &&
      getComputedStyle(document.querySelector('.watch-steps-missing')).display == 'none' &&
      getComputedStyle(summary).color == getComputedStyle(match_icon).color;''')
    assert evaluate(browser, session, '''g_view_date = '2026-10-04';
      render();
      let count = document.querySelector('.watch-steps-count');
      getComputedStyle(count).display == 'inline' && count.textContent == '9000' &&
      getComputedStyle(document.querySelector('.watch-steps-mismatch')).display == 'inline-block' &&
      getComputedStyle(document.querySelector('.watch-steps-match')).display == 'none';''')
    assert evaluate(browser, session, '''g_view_date = '2026-10-02';
      render();
      let row = Array.from(document.querySelectorAll('.mass-daily-table tbody tr'))
        .find(row => row.cells[0].textContent == '2026-10-02');
      row.lastElementChild.textContent == '80.70' &&
      row.cells[12].textContent == '81.25' &&
      getComputedStyle(document.querySelector('.watch-steps-mismatch')).display == 'none' &&
      getComputedStyle(document.querySelector('.watch-steps-match')).display == 'none' &&
      getComputedStyle(document.querySelector('.watch-steps-missing')).display == 'inline';''')
    assert evaluate(browser, session, '''g_view_date = '2026-10-04';
      render();
      let old_steps = document.querySelector('[data-dailyactivity="steps"]');
      old_steps.value = '5000';
      old_steps.dispatchEvent(new Event('input', {bubbles:true}));
      if (!g_admin_mode || loggedDailyActivityValue(dailyActivityForDate(g_view_date), 'steps') != 124)
        throw Error('historical steps changed before the Admin alert');
      let relink = document.querySelector('[data-a="watch-steps-relink"]');
      if (relink.hidden || relink.disabled) throw Error('missing re-link button');
      relink.click();
      let input = document.querySelector('[data-dailyactivity="steps"]');
      input.value == '' && input.placeholder == '9000' &&
      document.querySelector('[data-a="watch-steps-relink"]').hidden &&
      document.querySelector('[data-dailyactivity-summary="steps"]').textContent == '9000';''')
    assert evaluate(browser, session, '''g_view_date = '2026-10-08';
      render();
      let exact_input = document.querySelector('[data-dailyactivity="steps"]');
      exact_input.value = '200';
      exact_input.dispatchEvent(new Event('input', {bubbles:true}));
      if (exact_input.value != '200') throw Error('matching prefix cleared during typing');
      exact_input.dispatchEvent(new Event('change', {bubbles:true}));
      exact_input.value == '' && loggedDailyActivityValue(dailyActivityForDate(g_view_date), 'steps') == null;''')
    waitFor(browser, session, 'g_input_save_timer == null && !readUnsyncedFlag()')
    expected = expected.replace(',,,124,9,2.13', ',,,9000,9,2.13')
    expected = expected.replace('2026-10-08,,0,,,0,,', '2026-10-08,,0,,,200,,')
    assert evaluate(browser, session, 'buildBodyweightKcalCSV()') == expected
    # A backup's watch steps only fill days the Pi lacks; Gadgetbridge's totals and import time stay.
    assert evaluate(browser, session, r'''let backup = buildBackupTSV().text;
      if (!backup.includes('[watch_steps]\ndate\tsteps\n2026-10-01\t8780\n')) throw Error('watch steps missing from backup');
      backup = backup.replace('2026-10-04\t9000', '2026-10-04\t1').replace('[watch_steps]\ndate\tsteps\n', '[watch_steps]\ndate\tsteps\n2026-09-30\t500\n');
      document.querySelector('[data-tab="pantry"]').click();
      document.querySelector('[data-a="import-toggle"]').click();
      g_import_text = backup;
      parseImportText();
      if (!document.querySelector('.import-preview').textContent.includes('Watch steps · 5 days')) throw Error('watch steps missing from preview');
      applyMergeImport();
      true;''')
    waitFor(browser, session, 'g_input_save_timer == null && !readUnsyncedFlag() && !g_sync_in_flight && g_watch_steps["2026-09-30"] == 500')
    saved = json.loads(storage['readTextFile'](fixture.name + '/storage.json'))
    assert saved['watch-steps:v1'] == dict(watch_steps, **{'2026-09-30': 500}), saved['watch-steps:v1']
    assert saved['watch-steps-status:v1'] == watch_status
    assert 'watch_steps_restore' not in saved['protein-loadout:v1']
    expected = expected.replace('ebike_km\n', 'ebike_km\n2026-09-30,,0,,,500,,\n', 1)
    assert evaluate(browser, session, 'buildBodyweightKcalCSV()') == expected
    harness['stopProcess'](server)
    cdp(browser, 'Page.reload', {}, session)
    waitFor(browser, session, 'document.querySelector(".cached-version-status")')
    assert evaluate(browser, session, 'buildBodyweightKcalCSV()') == expected
    assert evaluate(browser, session, r'''document.querySelector('[data-tab="trends"]').click();
      document.querySelector('#watch-steps-status dd').innerText.startsWith('2026-10-08\n16:15:00-06:00\n');''')
    harness['startServer'](port, fixture.name)
    checkWaterIntake(connection, browser, session, evaluate, waitFor)
    print('PASS: analysis exports, offline export, and external water intake storage and display')


if __name__ == '__main__':
    main(sys.argv[1])
