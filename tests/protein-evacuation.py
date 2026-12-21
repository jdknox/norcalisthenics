"""Run from the repo root with python3 tests/protein-evacuation.py /path/to/chrome."""

import atexit
import csv
import http.client
import io
import json
import runpy
import subprocess
import sys
import tempfile
from datetime import datetime


def exportRows(connection, path='/api/protein-weigh-ins.csv'):
    connection.request('GET', path)
    response = connection.getresponse()
    assert response.status == 200
    return list(csv.DictReader(io.StringIO(response.read().decode())))


def checkLoggingDay(browser, session, connection, directory, evaluate, waitFor):
    path = directory + '/cs10e_step_ons.csv'
    header = 'unix_timestamp,iso8601_timestamp,weight_kg,impedance_ohms,source,LH20,LH100,RH20,RH100,LF20,LF100,RF20,RF100,T20,T100,context,notes,raw\n'
    handle = open(path, 'w', encoding='utf-8')
    handle.write(header)
    for timestamp in ['2026-12-07T23:59:45-06:00', '2026-12-08T00:00:15-06:00',
                      '2026-12-08T01:59:35-06:00', '2026-12-08T02:00:00-06:00']:
        seconds = int(datetime.fromisoformat(timestamp).timestamp())
        handle.write(f'{seconds},{timestamp},79.000,,B1,295,262,297,262,270,235,269,234,26.5,22.3,,,b1\n')
    handle.close()
    assert evaluate(browser, session, '''(() => {
      let realToday = todayISO;
      let realCalendar = currentCalendarISO;
      let realTimestamp = localLoggingTimestamp;
      let now = new Date('2026-12-07T23:55:00');
      todayISO = function testToday(date = now) { return realToday(date); };
      currentCalendarISO = function testCalendar(date = now) { return realCalendar(date); };
      localLoggingTimestamp = function testTimestamp(date = now) { return realTimestamp(date); };
      window.setLoggingTestTime = function setLoggingTestTime(value) { now = new Date(value); };
      g_view_date = todayISO();
      addMassWater(100);
      setLoggingTestTime('2026-12-08T00:20:00');
      g_scoop_items.push({key:'overnight-water', name:'Test water', scoop_g:100, protein_g:0, kcal:0, water_content:100});
      g_scoop_items.push({key:'overnight-recipe', name:'Test recipe', yield_g:100, scoop_g:100, protein_g:0, kcal:0,
        ingredients:[{item_key:'overnight-water', grams:100}]});
      pushLogEntry('overnight-recipe', 100, 0, 0, 1);
      setLoggingTestTime('2026-12-08T01:40:00');
      addMassWater(200);
      let water = massEventsForDate(g_view_date).find(event => event.water_volume_ml == 200);
      document.querySelector('[data-a="mass-event-edit"][data-event="' + water.id + '"]').click();
      let time = document.querySelector('[data-massedit="timestamp"]');
      time.value = '01:42';
      time.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('[data-a="mass-event-save"]').click();
      let dates = [todayISO(new Date('2026-12-08T00:59:59.999')), todayISO(new Date('2026-12-08T01:00:00')), todayISO()];
      let rejected_early_close = !closeLoggingDay('2026-12-08T01:41:00');
      let shown = document.getElementById('mass-event-log').textContent;
      let evening = shown.indexOf('23:55');
      let recipe = shown.indexOf('00:20 · next morning');
      let drink = shown.indexOf('01:42 · next morning');
      return rejected_early_close && dates.every(date => date == '2026-12-07') && water.timestamp == '2026-12-08T01:42' &&
        evening >= 0 && evening < recipe && recipe < drink &&
        sortedMassEvents(g_view_date).map(event => massEventTimeText(event)).join() == '23:55,00:20,01:42' &&
        foodWaterEvents(g_view_date)[0].timestamp.startsWith('2026-12-08T00:20') &&
        computeMassLedger(g_view_date).totals.water_in_ml == 400;
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    evaluate(browser, session, '''setLoggingTestTime('2026-12-08T02:00:15'); refreshBluetoothWeighIns();''')
    waitFor(browser, session, 'document.querySelectorAll(".scale-group-row").length == 2')
    assert evaluate(browser, session, '''(() => {
      let groups = document.querySelectorAll('.scale-group-row');
      groups[1].querySelector('[data-a="scale-context-open"]').click();
      let select = document.querySelector('[data-scale-context]');
      select.value = 'night_reference';
      select.dispatchEvent(new Event('change', {bubbles:true}));
      let button = document.querySelector('[data-a="scale-context-save"]');
      if (button.textContent != 'Save & close day') return false;
      button.click();
      let backup = parseBackupTSV(buildBackupTSV().text);
      return g_view_date == '2026-12-07' && todayISO() == '2026-12-08' &&
        loggingDays().at(-1).closed_at == '2026-12-08T02:00:00.000' &&
        document.querySelector('.scale-group-row:last-child .scale-context-badge')?.textContent == 'Before bed' &&
        backup.ok && backup.payload.log[g_view_date].at(-1).timestamp.startsWith('2026-12-08T00:20') &&
        backup.payload.mass_events[g_view_date].some(event => event.scale_data?.key == 'logging_day' && event.scale_data.value.closed_at);
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    rows = exportRows(connection, '/api/cs10e-impedance.csv')
    assert [(row['date'], row['context']) for row in rows] == [
        ('2026-12-07', ''), ('2026-12-07', ''), ('2026-12-07', 'night_reference'), ('2026-12-07', 'night_reference')
    ], rows
    rows = [row for row in exportRows(connection) if row['date'] == '2026-12-07']
    assert len(rows) == 2 and all(row['reading_count'] == '2' for row in rows)
    rows = [row for row in exportRows(connection, '/api/protein-water-mass.csv') if row['date'] == '2026-12-07']
    assert [row['timestamp'][:16] for row in rows] == ['2026-12-07T23:55', '2026-12-08T00:20', '2026-12-08T01:42']
    assert evaluate(browser, session, '''(() => {
      g_admin_mode = true;
      let water = massEventsForDate(g_view_date).find(event => event.water_volume_ml == 200);
      let moved = [];
      for (let [stored, typed] of [['2026-12-08T01:42', '23:58'], ['2026-12-08T23:20', '23:20'], ['2026-12-07T23:20', '01:42']])
      {
        water.timestamp = stored;
        render();
        document.querySelector('[data-a="mass-event-edit"][data-event="' + water.id + '"]').click();
        let time = document.querySelector('[data-massedit="timestamp"]');
        time.value = typed;
        time.dispatchEvent(new Event('input', {bubbles:true}));
        document.querySelector('[data-a="mass-event-save"]').click();
        moved.push(water.timestamp);
      }
      g_admin_mode = false;
      render();
      return moved.join() == '2026-12-07T23:58,2026-12-07T23:20,2026-12-08T01:42';
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    assert evaluate(browser, session, '''(() => {
      g_admin_mode = false;
      render();
      document.querySelector('[data-a="logging-day-reopen"]').click();
      if (!g_admin_mode || !loggingDays().at(-1).closed_at) return false;
      document.querySelector('[data-a="logging-day-reopen"]').click();
      setLoggingTestTime('2026-12-08T02:05:00');
      addMassWater(50);
      if (todayISO() != '2026-12-07' || computeMassLedger(g_view_date).totals.water_in_ml != 450) return false;
      setLoggingTestTime('2026-12-08T02:06:00');
      document.querySelector('[data-a="logging-day-end"]').click();
      document.querySelector('.logging-day-controls [data-a="date-today"]').click();
      setLoggingTestTime('2026-12-08T02:07:00');
      addMassWater(60);
      return g_view_date == '2026-12-08' && computeMassLedger(g_view_date).totals.water_in_ml == 60 &&
        !document.querySelector('[data-a="logging-day-reopen"]');
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    assert evaluate(browser, session, '''(() => {
      g_view_date = '2026-12-07';
      g_admin_mode = true;
      render();
      let groups = document.querySelectorAll('.scale-group-row');
      groups[1].querySelector('[data-a="scale-context-open"]').click();
      let button = document.querySelector('[data-a="scale-context-save"]');
      if (button.textContent != 'Save & close day') return false;
      button.click();
      let blocked_by_late_water = loggingDays().at(-2).closed_at == '2026-12-08T02:06:00.000' &&
        document.querySelector('.scale-edit-card [role="status"]')?.textContent.includes('02:05');
      cancelMassEventEdit();
      let blocked_by_next_day = !closeLoggingDay('2026-12-08T02:08:00');
      let moved = closeLoggingDay('2026-12-08T02:05:30');
      let days = loggingDays();
      g_admin_mode = false;
      g_view_date = todayISO();
      render();
      return blocked_by_late_water && blocked_by_next_day && moved &&
        days.at(-2).closed_at == '2026-12-08T02:05:30.000' && days.at(-1).started_at == '2026-12-08T02:05:30.000' &&
        loggingDateForTimestamp('2026-12-08T02:05:45', days) == '2026-12-08' && todayISO() == '2026-12-08';
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    checkNightPartner(browser, session, directory, evaluate, waitFor)


def checkNightPartner(browser, session, directory, evaluate, waitFor):
    etekcity = open(directory + '/impedance_data.csv', 'a', encoding='utf-8')
    for timestamp in ['2026-12-08T23:50:00-06:00', '2026-12-08T23:50:15-06:00', '2026-12-08T23:50:30-06:00']:
        seconds = int(datetime.fromisoformat(timestamp).timestamp())
        etekcity.write(f'{seconds},{timestamp},78.300,525\n')
    etekcity.close()
    cs10e = open(directory + '/cs10e_step_ons.csv', 'a', encoding='utf-8')
    for timestamp in ['2026-12-08T23:52:00-06:00', '2026-12-08T23:52:20-06:00', '2026-12-08T23:52:40-06:00']:
        seconds = int(datetime.fromisoformat(timestamp).timestamp())
        cs10e.write(f'{seconds},{timestamp},78.200,,B1,295,262,297,262,270,235,269,234,26.5,22.3,,,b1\n')
    cs10e.close()
    evaluate(browser, session, '''setLoggingTestTime('2026-12-08T23:55:00'); g_view_date = todayISO(); render(); refreshBluetoothWeighIns();''')
    waitFor(browser, session, 'document.querySelectorAll(".scale-group-row").length == 2 && !g_bluetooth_weigh_ins_pending')
    assert evaluate(browser, session, '''(() => {
      let records = scaleRecordsForDate(g_view_date);
      let groups = selectableScaleReadings(records).filter(reading => reading.source == 'bluetooth_average');
      let etekcity = groups.find(group => group.scale != 'cs10e');
      let cs10e = groups.find(group => group.scale == 'cs10e');
      document.querySelector('.scale-group-row[data-reading="' + etekcity.id + '"] [data-a="scale-context-open"]').click();
      let select = document.querySelector('[data-scale-context]');
      select.value = 'night_reference';
      select.dispatchEvent(new Event('change', {bubbles:true}));
      document.querySelector('[data-a="scale-context-save"]').click();
      records = scaleRecordsForDate('2026-12-08');
      let tagged = cs10e.readings.every(reading => records['context:' + reading.id] == 'night_reference') &&
        etekcity.readings.every(reading => records['context:' + reading.id] == 'night_reference');
      let closed = loggingDayRecord('2026-12-08').closed_at == '2026-12-08T23:52:40.000';
      g_view_date = '2026-12-08';
      g_admin_mode = true;
      render();
      document.querySelector('.scale-group-row[data-reading="' + cs10e.id + '"] [data-a="scale-context-open"]').click();
      document.querySelector('[data-a="scale-context-save"]').click();
      let kept = loggingDayRecord('2026-12-08').closed_at == '2026-12-08T23:52:40.000';
      cancelMassEventEdit();
      closeLoggingDay('2026-12-08T23:50:30');
      render();
      let pushed_out = !selectableScaleReadings(scaleRecordsForDate(g_view_date)).some(reading => reading.scale == 'cs10e');
      document.querySelector('.scale-group-row[data-reading="' + etekcity.id + '"] [data-a="scale-context-open"]').click();
      document.querySelector('[data-a="scale-context-save"]').click();
      let pulled_back = loggingDayRecord('2026-12-08').closed_at == '2026-12-08T23:52:40.000' &&
        selectableScaleReadings(scaleRecordsForDate(g_view_date)).some(reading => reading.id == cs10e.id);
      g_admin_mode = false;
      return tagged && closed && kept && pushed_out && pulled_back && todayISO() == '2026-12-09';
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')


def main(chrome):
    harness = runpy.run_path('tests/protein-offline-cache.py')
    cdp = harness['cdp']
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    fixture = tempfile.TemporaryDirectory(prefix='protein-evacuation-test-')
    atexit.register(fixture.cleanup)
    header = 'unix_timestamp,iso8601_timestamp,weight_kg,impedance_ohms\n'
    inputs = {
        'impedance_data.csv': (
            '1796389200,2026-12-04T07:00:00-06:00,78.250,520\n'
            '1796414400,2026-12-04T14:00:00-06:00,79.000,530\n'
        ),
        'weight_only.csv': '1796414760,2026-12-04T14:06:00-06:00,78.650,\n',
        'household_impedance_data.csv': '1796389260,2026-12-04T07:01:00-06:00,65.000,550\n',
        'household_weight_only.csv': '1796389320,2026-12-04T07:02:00-06:00,65.050,\n'
    }
    for filename, rows in inputs.items():
        handle = open(fixture.name + '/' + filename, 'w', encoding='utf-8')
        handle.write(header + rows)
        handle.close()
    server, port = harness['startServer'](0, fixture.name)
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    assert len(exportRows(connection)) == 3
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = cdp(browser, 'Target.createTarget', {'url': 'about:blank'})['result']['targetId']
    session = cdp(browser, 'Target.attachToTarget', {'targetId': target, 'flatten': True})['result']['sessionId']
    cdp(browser, 'Page.navigate', {'url': f'http://127.0.0.1:{port}/protein-loadout.html'}, session)
    waitFor(browser, session, 'navigator.serviceWorker.controller && !g_load_in_flight && !g_sync_in_flight')
    evaluate(browser, session, '''g_view_date = '2026-12-04';
      document.querySelector('[data-tab="mass"]').click();''')
    waitFor(browser, session, 'document.querySelectorAll("#mass-event-log .scale-log-row").length == 3 && !g_load_in_flight && !g_sync_in_flight')
    assert evaluate(browser, session, '''(function checkPastDayContext()
    {
      let row = document.querySelector('.scale-log-row');
      let id = row.dataset.reading;
      let selector = '.scale-log-row[data-reading="' + id + '"]';
      row.scrollIntoView({block:'center', behavior:'instant'});
      let top = row.getBoundingClientRect().top;
      row.querySelector('[data-a="scale-context-open"]').click();
      let context = document.querySelector('[data-scale-context]');
      if (!g_admin_mode || !context || scaleRecordsForDate(g_view_date)['context:' + id]) return false;
      if (Math.abs(document.querySelector(selector).getBoundingClientRect().top - top) > 1) throw Error('enabling Admin moved the reading');
      document.querySelector('.admin-banner [data-a="admin-toggle"]').click();
      if (Math.abs(document.querySelector(selector).getBoundingClientRect().top - top) > 1) throw Error('exiting Admin moved the reading');
      context = document.querySelector('[data-scale-context]');
      context.value = 'night_reference';
      context.dispatchEvent(new Event('change', {bubbles:true}));
      document.querySelector('[data-a="scale-context-save"]').click();
      if (!g_admin_mode || document.querySelector('[data-scale-context]').value != 'night_reference' ||
          scaleRecordsForDate(g_view_date)['context:' + id]) return false;
      document.querySelector('[data-a="mass-event-cancel"]').click();
      document.querySelector(selector + ' [data-a="scale-context-open"]').click();
      document.querySelector('.scale-log-editor [data-a="scale-reading-include"]').click();
      let ignored = document.querySelector('#scale-ignored-readings [data-a="scale-reading-include"][data-reading="' + id + '"]');
      if (!ignored || document.querySelector('.scale-log-row[data-reading="' + id + '"]')) return false;
      ignored.click();
      return Boolean(document.querySelector('.scale-log-row[data-reading="' + id + '"]'));
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    assert evaluate(browser, session, '''let summary = document.getElementById('mass-summary-details');
      if (summary.open) throw Error('mass summary should start collapsed');
      summary.querySelector('summary').click();
      render();
      document.getElementById('mass-summary-details').open;''')
    assert evaluate(browser, session, '''window.editScaleRow = function editScaleRow(selector)
      {
        document.querySelector(selector + ' [data-a="scale-context-open"]').click();
        document.querySelector(selector + ' > .scale-log-editor [data-a="scale-reading-edit"]').click();
      };
      document.querySelector('[data-a="scale-reference-set"]').click();
      let marked = document.querySelector('.scale-reference');
      document.querySelectorAll('.scale-reference-marker').length == 1 &&
      getComputedStyle(marked.querySelector('.mass-event-title .body-weight')).color ==
        getComputedStyle(marked.querySelector('.scale-reference-marker')).color;''')
    assert evaluate(browser, session, '''g_mass_events[g_view_date].push({
        id:'linked-checkpoint', timestamp:g_view_date + 'T14:01', event_type:'checkpoint_weight', body_mass_kg:79
      });
      render();
      editScaleRow('.scale-log-row[data-reading="checkpoint:linked-checkpoint"]');
      let link = document.querySelector('[data-scale-edit="link"]');
      link.selectedIndex = 1;
      link.dispatchEvent(new Event('change', {bubbles:true}));
      document.querySelector('[data-scale-edit="clothing"]').click();
      document.querySelector('[data-a="mass-event-save"]').click();
      document.querySelectorAll('#mass-event-log .scale-log-row').length == 3 &&
      document.querySelector('.scale-log-row[data-reading="checkpoint:linked-checkpoint"]').textContent.includes('530 Ω');''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="evacuation-open"]').click();
      document.querySelector('.scale-log-row [data-role="before"]').click();
      document.querySelector('.scale-log-row [data-role="after"]').click();
      document.getElementById('evacuation-preview').textContent == '78.10 kg − 0.35 kg = 77.75 kg';''')
    evaluate(browser, session, 'document.querySelector(\'[data-a="evacuation-save"]\').click()')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    rows = exportRows(connection)
    assert rows[0]['raw_weight_kg'] == '78.250' and rows[0]['impedance_ohms'] == '520'
    assert rows[0]['adjusted_reference_kg'] == '77.750'
    assert rows[1]['impedance_ohms'] == '530' and rows[1]['linked_checkpoint_id'] == 'checkpoint:linked-checkpoint'
    assert rows[1]['checkpoint_id'] == ''
    assert rows[2]['checkpoint_id'] == rows[1]['linked_checkpoint_id']
    assert rows[2]['impedance_ohms'] == '' and rows[3]['impedance_ohms'] == ''
    assert evaluate(browser, session, '''editScaleRow('.scale-reference');
      let grams = document.querySelector('[data-scale-edit="grams"]');
      grams.value = '225';
      grams.dispatchEvent(new Event('input', {bubbles:true}));
      if (document.getElementById('scale-edit-preview').textContent != 'Corrected ' + fmt2(78.025) + ' kg'
          || !document.querySelector('.scale-adjusted-reference').textContent.includes('77.75 kg')) throw Error('unsaved clothing preview');
      document.querySelector('[data-a="scale-reading-save"]').click();
      document.querySelector('.scale-adjusted-reference').textContent.includes(fmt2(77.675) + ' kg');''')
    assert evaluate(browser, session, '''editScaleRow('.scale-reference');
      document.querySelector('[data-scale-edit="clothing"]').click();
      if (document.getElementById('scale-edit-preview').textContent != 'Corrected 78.25 kg') throw Error('toggle preview');
      document.querySelector('[data-a="scale-reading-save"]').click();
      document.querySelector('.scale-adjusted-reference').textContent.includes('77.90 kg');''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="evacuation-open"]').click();
      document.querySelector('[data-a="evacuation-pick"][data-role="after"][data-reading="manual"]').click();
      let manual = document.querySelector('[data-evacuation-weight="after"]');
      manual.value = '78.60';
      manual.dispatchEvent(new Event('input', {bubbles:true}));
      document.getElementById('evacuation-preview').textContent.endsWith('77.85 kg');''')
    evaluate(browser, session, 'document.querySelector(\'[data-a="evacuation-save"]\').click()')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    assert exportRows(connection)[0]['adjusted_reference_kg'] == '77.850'
    assert evaluate(browser, session, '''parseBackupTSV(buildBackupTSV().text).payload.mass_events['2026-12-04']
      .some(event => event.scale_data?.value?.after?.raw_weight_kg == 78.6);''')
    evaluate(browser, session, 'document.querySelector(\'[data-a="evacuation-remove"]\').click()')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    rows = exportRows(connection)
    assert len(rows) == 5 and rows[0]['adjusted_reference_kg'] == '' and rows[-1]['raw_weight_kg'] == '78.600'
    assert evaluate(browser, session, '''g_admin_mode = true;
      render();
      document.querySelector('[data-a="mass-event-delete"][data-event="linked-checkpoint"]').click();
      document.querySelector('.mass-event.deleted [aria-label="Restore checkpoint"]') != null;''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    assert all(row['linked_checkpoint_id'] != 'checkpoint:linked-checkpoint' for row in exportRows(connection))
    evaluate(browser, session, '''document.querySelector('[data-a="mass-event-delete"][data-event="linked-checkpoint"]').click();''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    assert evaluate(browser, session, '''document.querySelector('[data-a="admin-toggle"]').click();
      if (document.querySelector('[data-a="mass-event-restore"][data-event="linked-checkpoint"]')) throw Error('hidden checkpoint visible outside Admin');
      document.querySelector('[data-a="admin-toggle"]').click();
      document.querySelector('[data-a="mass-event-restore"][data-event="linked-checkpoint"]').click();
      document.querySelector('.scale-log-row[data-reading="checkpoint:linked-checkpoint"]').textContent.includes('530 Ω');''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    assert any(row['linked_checkpoint_id'] == 'checkpoint:linked-checkpoint' for row in exportRows(connection))
    assert evaluate(browser, session, '''let backup = parseBackupTSV(buildBackupTSV().text).payload;
      let restored = backup.mass_events['2026-12-04'].find(event => event.id == 'linked-checkpoint');
      if (!restored.restored_at || massEventIsDeleted(restored)) throw Error('restore missing from backup');
      let stale = {id:restored.id, delete_count:2, deleted_at:'2026-12-04T21:00:00Z'};
      mergeMassEventState(stale, restored);
      if (massEventIsDeleted(stale)) throw Error('restore did not merge');
      markMassEventDeleted(stale);
      mergeMassEventState(stale, restored);
      massEventIsDeleted(stale);''')
    handle = open(fixture.name + '/impedance_data.csv', 'a', encoding='utf-8')
    handle.write('1796475600,2026-12-05T07:00:00-06:00,78.020,520\n')
    handle.write('1796475630,2026-12-05T07:00:30-06:00,80.000,900\n')
    handle.write('1796475660,2026-12-05T07:01:00-06:00,78.080,525\n')
    handle.close()
    handle = open(fixture.name + '/weight_only.csv', 'a', encoding='utf-8')
    handle.write('1796475690,2026-12-05T07:01:30-06:00,78.050,\n')
    handle.close()
    group = exportRows(connection)[-1]
    assert group['source'] == 'bluetooth_average' and group['corrected_weight_kg'] == '77.900'
    assert group['reading_count'] == '3' and group['impedance_count'] == '2' and group['impedance_ohms'] == '522.5'
    raw_rows = exportRows(connection, '/api/protein-weigh-ins.csv?raw=1')
    assert len(raw_rows) == 9 and any(row['raw_weight_kg'] == '80.000' and row['impedance_ohms'] == '900' and
                                      row['ignored'] == '1' for row in raw_rows)
    evaluate(browser, session, "g_view_date = '2026-12-05'; render(); refreshBluetoothWeighIns();")
    waitFor(browser, session, 'document.querySelector(".scale-group-row")')
    assert evaluate(browser, session, '''let group = document.querySelector('.scale-group-row');
      let ignored = document.querySelector('#scale-ignored-readings .excluded > span');
      group.querySelector('.mass-event-title').textContent == '77.90 kg · 522.5 Ω' &&
      group.querySelector('summary').textContent == 'Mean of 3 readings · 2 with impedance' &&
      group.textContent.includes('possible reset') &&
      document.querySelector('#scale-ignored-readings summary').textContent == 'Ignored Bluetooth readings (1)' &&
      ignored.textContent.includes('Etekcity') && getComputedStyle(ignored).textDecorationLine == 'line-through';''')
    assert evaluate(browser, session, '''document.querySelector('.scale-group-row summary').click();
      document.querySelector('.scale-group-row [data-a="scale-reading-include"]:not([data-include])').click();
      document.querySelector('.scale-group-row .mass-event-title').textContent.endsWith('525.0 Ω');''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    assert exportRows(connection)[-1]['impedance_ohms'] == '525.0'
    evaluate(browser, session, 'document.querySelector(\'[data-a="scale-group-split"]\').click()')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    assert evaluate(browser, session, '''!document.querySelector('.scale-group-row') &&
      document.querySelectorAll('.scale-log-row').length == 2 &&
      document.querySelector('#scale-ignored-readings summary').textContent == 'Ignored Bluetooth readings (2)';''')
    assert all(row['source'] == 'bluetooth' for row in exportRows(connection)[-2:])
    handle = open(fixture.name + '/impedance_data.csv', 'a', encoding='utf-8')
    handle.write('1796476080,2026-12-05T07:08:00-06:00,77.600,528\n')
    handle.write('1796476110,2026-12-05T07:08:30-06:00,77.660,532\n')
    handle.close()
    evaluate(browser, session, 'refreshBluetoothWeighIns()')
    waitFor(browser, session, 'document.querySelector(".scale-group-row") && !g_bluetooth_weigh_ins_pending')
    assert evaluate(browser, session, '''document.querySelector('[data-a="scale-group-join"]').click();
      document.querySelectorAll('.scale-group-row').length == 2;''')
    assert evaluate(browser, session, '''g_mass_events[g_view_date].push({
        id:'between-means', timestamp:g_view_date + 'T07:04', event_type:'water', water_volume_ml:200, mass_in_kg:0.2
      });
      render();
      let groups = document.querySelectorAll('.scale-group-row');
      let row = Array.from(document.querySelectorAll('.mass-daily-table tbody tr'))
        .find(row => row.cells[0].textContent == g_view_date);
      !groups[0].textContent.includes('Mass out') && groups[1].textContent.includes('Mass out 635 g') &&
        row.cells[4].textContent == '635 g' &&
        !rawMassEventsForDate(g_view_date).some(isMassCheckpoint);''')
    assert evaluate(browser, session, '''document.querySelector('.scale-group-row [data-a="scale-reference-set"]').click();
      let ref = scaleReference(scaleRecordsForDate(g_view_date));
      ref.source == 'bluetooth_average' && ref.readings.length == 2 && ref.impedance_ohms == 525;''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="evacuation-open"]').click();
      document.querySelector('.scale-group-row [data-role="before"]').click();
      document.querySelector('.scale-group-row [data-role="after"]').click();
      document.getElementById('evacuation-preview').textContent.endsWith('77.48 kg');''')
    evaluate(browser, session, 'document.querySelector(\'[data-a="evacuation-save"]\').click()')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    ref = next(row for row in exportRows(connection) if row['date'] == '2026-12-05' and row['daily_reference'] == '1')
    assert ref['corrected_weight_kg'] == '77.915' and ref['adjusted_reference_kg'] == '77.480'
    assert evaluate(browser, session, '''g_mass_events[g_view_date].push({
        id:'mean-checkpoint', timestamp:g_view_date + 'T07:01', event_type:'checkpoint_weight', body_mass_kg:77.92
      });
      g_admin_mode = false;
      render();
      editScaleRow('.scale-log-row[data-reading="checkpoint:mean-checkpoint"]');
      let mean_choice = document.querySelector('[data-scale-edit="link"] option[value^="mean:"]');
      if (!mean_choice || !mean_choice.textContent.includes('mean of 2')) throw Error('mean absent from checkpoint link choices');
      let menu = mean_choice.parentElement;
      menu.value = mean_choice.value;
      menu.dispatchEvent(new Event('change', {bubbles:true}));
      document.querySelector('[data-a="scale-reading-save"], [data-a="mass-event-save"]').click();
      document.querySelector('.scale-log-row[data-reading="checkpoint:mean-checkpoint"]').textContent.includes('525 Ω') &&
        document.querySelectorAll('.scale-group-row').length == 1 &&
        hydrationMassLedger(g_view_date, massScaleForDate(g_view_date)).totals.checkpoint_count == 2 &&
        document.querySelector('.scale-group-row').textContent.includes('Mass out 640 g');''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="evacuation-open"]').click();
      let before = document.querySelector('[data-reading="checkpoint:mean-checkpoint"] [data-role="before"]');
      if (before?.getAttribute('aria-pressed') != 'true') throw Error('linked mean lost its Before selection');
      document.querySelector('[data-a="evacuation-cancel"]').click();
      document.querySelector('.scale-adjusted-reference').textContent.endsWith('77.48 kg');''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    handle = open(fixture.name + '/impedance_data.csv', 'a', encoding='utf-8')
    handle.write('1796475710,2026-12-05T07:01:50-06:00,78.150,580\n')
    handle.close()
    rows = exportRows(connection)
    after_late = next(row for row in rows if row['date'] == '2026-12-05' and row['daily_reference'] == '1')
    assert after_late['corrected_weight_kg'] == ref['corrected_weight_kg']
    assert after_late['adjusted_reference_kg'] == ref['adjusted_reference_kg']
    assert after_late['linked_checkpoint_id'] == 'checkpoint:mean-checkpoint' and after_late['impedance_ohms'] == '525.0'
    assert any(row['impedance_ohms'] == '580' and row['source'] == 'bluetooth' for row in rows)
    raw_rows = exportRows(connection, '/api/protein-weigh-ins.csv?raw=1')
    assert all(row['source'] != 'bluetooth_average' for row in raw_rows)
    assert any(row['checkpoint_id'] == after_late['linked_checkpoint_id'] for row in raw_rows)
    assert any(row['linked_checkpoint_id'] == after_late['linked_checkpoint_id'] for row in raw_rows)
    evaluate(browser, session, 'refreshBluetoothWeighIns()')
    waitFor(browser, session, 'g_bluetooth_weigh_ins.some(reading => reading.impedance_ohms == 580) && !g_bluetooth_weigh_ins_pending')
    evaluate(browser, session, '''document.querySelector('[data-tab="pantry"]').click();
      document.querySelector('[data-a="export-toggle"]').click();
      document.querySelector('[data-f="tsv"]').click();''')
    waitFor(browser, session, 'g_scale_backup_fresh && !g_scale_backup_pending')
    backup_text = evaluate(browser, session, 'buildBackupTSV().text')
    assert '[scale_readings]\n' in backup_text
    assert all(filename + '\t' in backup_text for filename in inputs)
    expected_weigh_ins = exportRows(connection)
    connection.close()
    harness['stopProcess'](server)
    cdp(browser, 'Page.reload', {}, session)
    waitFor(browser, session, 'document.querySelector(".cached-version-status")')
    evaluate(browser, session, '''g_view_date = '2026-12-04';
      document.querySelector('[data-tab="mass"]').click();''')
    assert evaluate(browser, session, 'document.querySelectorAll("#mass-event-log .scale-log-row").length == 4')
    assert evaluate(browser, session, '''g_view_date = '2026-12-05'; render();
      document.querySelector('.scale-adjusted-reference').textContent.endsWith('77.48 kg') &&
      document.querySelectorAll('.scale-group-row').length == 1 &&
      document.querySelector('.scale-group-row').textContent.includes('Mass out 640 g');''')
    assert evaluate(browser, session, 'buildBackupTSV().text.split("[scale_readings]")[1]') == backup_text.split('[scale_readings]')[1]

    local = tempfile.TemporaryDirectory(prefix='protein-scale-restore-test-')
    atexit.register(local.cleanup)
    primary_path = local.name + '/impedance_data.csv'
    primary_text = header + '1796389200,2026-12-04T07:00:00-06:00,78.250,520\n'
    handle = open(primary_path, 'w', encoding='utf-8')
    handle.write(primary_text)
    handle.close()
    _, local_port = harness['startServer'](0, local.name)
    connection = http.client.HTTPConnection('127.0.0.1', local_port, timeout=5)
    cdp(browser, 'Page.navigate', {'url': f'http://127.0.0.1:{local_port}/protein-loadout.html'}, session)
    waitFor(browser, session, 'navigator.serviceWorker.controller && !g_load_in_flight && !g_sync_in_flight')

    def restore(text, mode):
        evaluate(browser, session, f'''
          g_import_text = {json.dumps(text)};
          parseImportText();
          if (!g_import_pending) throw Error(g_import_status);
          {mode}();''')
        waitFor(browser, session, '!g_import_pending && !g_scale_restores.length && !g_sync_in_flight && !readUnsyncedFlag()')
        handle = open(local.name + '/storage.json', encoding='utf-8')
        state = json.load(handle)
        handle.close()
        return state['protein-restored-scale:v1']

    generation = restore(backup_text, 'applyReplaceImport')
    directory = local.name + '/restored-scale/' + generation
    for filename in inputs:
        handle = open(directory + '/' + filename, encoding='utf-8')
        assert handle.readline() == header
        assert handle.readline()
        handle.close()
    assert exportRows(connection) == expected_weigh_ins
    evaluate(browser, session, '''g_view_date = '2026-12-05';
      document.querySelector('[data-tab="mass"]').click();''')
    waitFor(browser, session, 'document.querySelector(".scale-group-row")?.textContent.includes("Mass out 640 g")')

    old_backup, scale_rows = backup_text.split('[scale_readings]', 1)
    assert restore(old_backup, 'applyReplaceImport') == generation
    extra_row = 'weight_only.csv\t1796476200\t2026-12-05T07:10:00-06:00\t78.100\t\n'
    merged = restore(backup_text + extra_row, 'applyMergeImport')
    assert merged != generation
    assert restore(backup_text + extra_row, 'applyMergeImport') == merged
    assert restore(old_backup + '[scale_readings]' + scale_rows, 'applyReplaceImport') == generation
    handle = open(primary_path, encoding='utf-8')
    assert handle.read() == primary_text
    handle.close()
    handle = open(primary_path, 'a', encoding='utf-8')
    handle.write(
        '1796544000,2026-12-06T08:00:00-06:00,79.900,520\n'
        '1796544110,2026-12-06T08:01:50-06:00,79.940,530\n'
        '1796544220,2026-12-06T08:03:40-06:00,79.960,540\n'
        '1796544360,2026-12-06T08:06:00-06:00,79.980,550\n'
    )
    handle.close()
    evaluate(browser, session, '''g_view_date = '2026-12-06';
      if (g_active_tab != 'mass') document.querySelector('[data-tab="mass"]').click();
      render();
      refreshBluetoothWeighIns();''')
    waitFor(browser, session, 'document.querySelector(".scale-group-row") && document.querySelectorAll(".scale-log-row").length == 2')
    rows = [row for row in exportRows(connection) if row['date'] == '2026-12-06']
    assert [row['reading_count'] for row in rows] == ['3', '1']
    assert evaluate(browser, session, '''let row = '.scale-log-row:not(.scale-group-row)';
      document.querySelector(row + ' [data-a="scale-context-open"]').click();
      document.querySelector(row + ' > .scale-log-editor [data-a="scale-reading-edit"]').click();
      let select = document.querySelector('[data-scale-edit="group"]');
      select.selectedIndex = 1;
      select.dispatchEvent(new Event('change', {bubbles:true}));
      document.querySelector('[data-a="scale-reading-save"]').click();
      document.querySelectorAll('.scale-log-row').length == 1 &&
        document.querySelector('.scale-group-row summary').textContent == 'Mean of 4 readings';''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    rows = [row for row in exportRows(connection) if row['date'] == '2026-12-06']
    assert len(rows) == 1 and rows[0]['reading_count'] == '4' and rows[0]['impedance_ohms'] == '535.0'
    assert sum(row['date'] == '2026-12-06' for row in exportRows(connection, '/api/protein-weigh-ins.csv?raw=1')) == 4
    assert evaluate(browser, session, '''g_admin_mode = true;
      for (let [minute, volume] of [['00', 100], ['05', 200], ['10', 300], ['15', 50], ['21', 25]])
      {
        g_mass_events[g_view_date].push({
          id:'water-' + minute, timestamp:g_view_date + 'T09:' + minute, event_type:'water',
          water_volume_ml:volume, mass_in_kg:volume/1000
        });
      }
      g_mass_events[g_view_date].push({
        id:'water-boundary', timestamp:g_view_date + 'T09:12', event_type:'checkpoint_weight', body_mass_kg:80
      });
      render();
      let group = document.querySelector('.mass-water-group');
      if (group.open || group.querySelector('.mass-water-group-count').textContent != '3 entries' ||
          group.querySelector('.mass-event-amount').textContent != '+600 mL' ||
          document.querySelectorAll('.mass-water-group').length != 1) throw Error('water group');
      group.querySelector('summary').click();
      group.querySelector('[data-a="mass-event-edit"][data-event="water-05"]').click();
      let volume = document.querySelector('[data-massedit="water_volume"]');
      volume.value = '250';
      volume.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('[data-a="mass-event-save"]').click();
      let updated = document.querySelector('.mass-water-group');
      updated.open && updated.querySelector('.mass-event-amount').textContent == '+650 mL' &&
        massSummaryForDate(g_view_date).water_in_ml == 725;''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    handle = open(primary_path, 'a', encoding='utf-8')
    handle.write(
        '1796563107,2026-12-06T13:18:27-06:00,79.340,529\n'
        '1796563111,2026-12-06T13:18:31-06:00,79.330,530\n'
        '1796563220,2026-12-06T13:20:20-06:00,78.580,525\n'
        '1796563221,2026-12-06T13:20:21-06:00,78.570,530\n'
    )
    handle.close()
    evaluate(browser, session, 'refreshBluetoothWeighIns()')
    afternoon_picks = '[data-scale-group-pick][value^="bluetooth:1796563"]'
    waitFor(browser, session, f'''document.querySelectorAll('{afternoon_picks}').length == 4''')
    for remaining in (2, 0):
        assert evaluate(browser, session, f'''(() =>
        {{
          let selector = document.getElementById('scale-group-selection');
          selector.querySelector('summary').click();
          let picks = selector.querySelectorAll('{afternoon_picks}');
          let button = selector.querySelector('button');
          picks[0].click();
          if (!button.disabled) return false;
          picks[1].click();
          button.click();
          return document.querySelectorAll('{afternoon_picks}').length == {remaining};
        }})()''')
        waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    afternoon = [row for row in exportRows(connection)
                 if row['date'] == '2026-12-06' and row['timestamp'][11:13] == '13']
    assert len(afternoon) == 2
    assert all(row['source'] == 'bluetooth_average' and row['reading_count'] == '2' for row in afternoon)
    assert evaluate(browser, session, '''(() => {
      let means = massScaleForDate(g_view_date).grouping.visible.filter(reading =>
        reading.source == 'bluetooth_average' && reading.timestamp.slice(11, 13) == '13');
      document.querySelector('[data-a="scale-reference-set"][data-reading="' + means[0].id + '"]').click();
      let panel = document.getElementById('scale-group-selection');
      panel.open = true;
      for (let mean of means)
        panel.querySelector('[data-scale-group-pick][value="' + mean.id + '"]').click();
      panel.querySelector('[data-a="scale-group-create"]').click();
      let records = scaleRecordsForDate(g_view_date);
      let reference = scaleReference(records);
      return reference.reading_count == 4 && reference.readings.every(reading => reading.timestamp.slice(11, 13) == '13');
    })()''')
    waitFor(browser, session, '!g_sync_in_flight && !readUnsyncedFlag()')
    afternoon = [row for row in exportRows(connection)
                 if row['date'] == '2026-12-06' and row['timestamp'][11:13] == '13']
    assert [row['reading_count'] for row in afternoon] == ['4']
    assert afternoon[0]['daily_reference'] == '1'
    checkLoggingDay(browser, session, connection, local.name, evaluate, waitFor)
    connection.close()
    print('PASS: rolling water and weigh-in groups, checkpoint links, offline backup, TSV restore, and logging days across midnight')


if __name__ == '__main__':
    main(sys.argv[1])
