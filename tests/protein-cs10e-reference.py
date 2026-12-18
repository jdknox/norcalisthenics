"""Run from the repo root with python3 tests/protein-cs10e-reference.py /path/to/chrome."""

import atexit
import csv
import http.client
import io
import json
import math
import os
import runpy
import subprocess
import sys
import tempfile
from datetime import datetime


def exportRows(connection, path):
    connection.request('GET', path)
    response = connection.getresponse()
    assert response.status == 200
    return list(csv.DictReader(io.StringIO(response.read().decode())))


def writeFile(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path, 'w', encoding='utf-8')
    handle.write(text)
    handle.close()


def main(chrome):
    # CS10E weigh-ins group by time alone; the Etekcity's weight band would leave these 2026-12-11 14:30 ones apart.
    server_code = runpy.run_path('shared-server.py')
    for scale, grouped in (('cs10e', True), ('etekcity', False)):
        batch = [{'id': f'{scale}:{index}', 'scale': scale, 'raw_weight_kg': kilograms}
                 for index, kilograms in enumerate((77.85, 78.25, 77.85, 78.25, 78.00))]
        server_code['markBluetoothGroup'](batch)
        assert all((reading.get('group_id') == batch[0]['id'] and not reading['suspected_reset']) == grouped for reading in batch)
    uneven_batch = [{'id': f'older:{index}', 'scale': 'etekcity', 'raw_weight_kg': kilograms}
                    for index, kilograms in enumerate((78.00, 78.01, 78.02, 78.03, 78.08, 78.20, 78.42))]
    server_code['markBluetoothGroup'](uneven_batch)
    assert all(reading.get('group_id') == 'older:0' and not reading['suspected_reset'] for reading in uneven_batch[:6])
    assert 'group_id' not in uneven_batch[-1]
    mixed_session = {'source':'bluetooth_average', 'readings':[{'id':'a', 'context':'pre_workout'}, {'id':'b', 'context':'pre_workout'}]}
    assert server_code['weighInLabels'](mixed_session, {'session_type:b':'cardio'}) == ('pre_workout', '', '', 'mixed')
    assert server_code['scaleReadingIgnored']('a', {}, suspected_reset=True)
    assert not server_code['scaleReadingIgnored']('a', {'include:a':True}, suspected_reset=True)
    harness = runpy.run_path('tests/protein-offline-cache.py')
    cdp = harness['cdp']
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    fixture = tempfile.TemporaryDirectory(prefix='protein-cs10e-test-')
    atexit.register(fixture.cleanup)
    header = 'unix_timestamp,iso8601_timestamp,weight_kg,impedance_ohms\n'
    writeFile(fixture.name + '/impedance_data.csv', header + '1796562000,2026-12-06T07:00:00-06:00,78.000,520\n')
    # The CS10E logger writes one row per step-on: the weigh-in, then the segment impedances measured
    # right after it. A weigh-in the scale sent no measurement for is a step-on without them.
    channels = 'LH20,LH100,RH20,RH100,LF20,LF100,RF20,RF100,T20,T100'
    ohms = '295.0,262.0,297.0,262.0,270.0,235.0,269.0,234.0,26.5,22.3'
    writeFile(fixture.name + '/cs10e_step_ons.csv', header.rstrip('\n') + f',source,{channels},context,notes,raw\n'
              f'1796477400,2026-12-05T07:30:00-06:00,77.800,,none,,,,,,,,,,,,no measurement,\n'
              f'1796562300,2026-12-06T07:05:00-06:00,77.900,,B1,{ohms},,,b1\n'
              f'1796562340,2026-12-06T07:05:40-06:00,77.900,,B1,{ohms.replace("295.0", "296.0")},test,socks,b1\n'
              f'1796563800,2026-12-06T07:30:00-06:00,77.800,,B1,{ohms.replace("295.0", "297.0")},pre_workout,,b1\n')
    server, port = harness['startServer'](0, fixture.name)
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    connection.request('GET', '/api/protein-weigh-ins')
    readings = json.loads(connection.getresponse().read())
    assert [(reading['id'], 'ohms' in reading) for reading in readings if reading['scale'] == 'cs10e'] == [
        ('cs10e:1796477400:77.800:', False), ('cs10e:1796562300:77.900:', True),
        ('cs10e:1796562340:77.900:', True), ('cs10e:1796563800:77.800:', True)], readings
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = cdp(browser, 'Target.createTarget', {'url': 'about:blank'})['result']['targetId']
    session = cdp(browser, 'Target.attachToTarget', {'targetId': target, 'flatten': True})['result']['sessionId']
    cdp(browser, 'Page.navigate', {'url': f'http://127.0.0.1:{port}/protein-loadout.html'}, session)
    waitFor(browser, session, 'navigator.serviceWorker.controller && !g_load_in_flight && !g_sync_in_flight')
    evaluate(browser, session, '''g_view_date = '2026-12-06';
      document.querySelector('[data-tab="mass"]').click();''')
    waitFor(browser, session, 'document.querySelector(".scale-group-row") && document.querySelectorAll("#mass-event-log .scale-log-row").length == 3')
    # The CS10E mean gets the impedance reference; the Etekcity reading keeps the weight reference.
    assert evaluate(browser, session, '''window.editScaleRow = function editScaleRow(selector)
      {
        document.querySelector(selector + ' [data-a="scale-context-open"]').click();
        document.querySelector(selector + ' > .scale-log-editor [data-a="scale-reading-edit"]').click();
      };
      window.clearScaleReference = function clearScaleReference(key)
      {
        document.querySelector('[data-a="scale-reference-options"][data-reference="' + key + '"]').click();
        document.querySelector('[data-a="scale-reference-set"][data-reference="' + key + '"]:not([data-reading])').click();
      };
      let selector = '.scale-group-row [data-a="scale-reference-set"]';
      let button = document.querySelector(selector);
      if (button.textContent != 'Set impedance reference') throw Error('CS10E mean offers ' + button.textContent);
      button.click();
      if (!g_admin_mode || scaleRecordsForDate(g_view_date).impedance_reference ||
          !document.querySelector('.admin-banner').textContent.includes('editing 2026-12-06'))
        throw Error('historical reference must wait for Admin mode');
      document.querySelector(selector).click();
      document.querySelector('[data-a="scale-reference-set"][data-reference="reference"]').click();
      let records = scaleRecordsForDate(g_view_date);
      let markers = Array.from(document.querySelectorAll('.scale-reference-marker'), marker => marker.textContent).sort();
      scaleReference(records).id.startsWith('bluetooth:') && records.impedance_reference.id.startsWith('mean:cs10e:') &&
        markers.join() == 'Impedance reference,Weight reference' &&
        !document.querySelector('.scale-group-row .scale-reference-adjusted');''')
    single_row = '.scale-log-row:not(.scale-group-row)[data-reading^="cs10e:"]'
    assert evaluate(browser, session, f'''let badge = '[data-a="scale-reference-options"][data-reference="impedance_reference"]';
      let candidate = '{single_row} [data-a="scale-reference-set"]';
      let hidden = !document.querySelector(candidate);
      document.querySelector(badge).click();
      let revealed = document.querySelector(candidate).textContent == 'Set impedance reference' &&
        !document.querySelector('[data-a="scale-reference-set"][data-reference="reference"]');
      document.querySelector(badge).click();
      hidden && revealed && !document.querySelector(candidate);''')
    # CS10E rows show body water from the segments and the Etekcity weight, not the CS10E's own weight.
    weight = (78000 - evaluate(browser, session, 'SCALE_CLOTHING_GRAMS'))/1000
    a = math.log(50/20)/math.log(100/20)
    left_arm, right_arm, trunk, left_leg, right_leg = [
        low**(1 - a)*high**a for low, high in [(297, 262), (297, 262), (26.5, 22.3), (270, 235), (269, 234)]
    ]
    whole_50 = (left_arm + right_arm)/2 + trunk + (left_leg + right_leg)/2
    total = 1.203 + 0.449*188*188/whole_50 + 0.176*weight
    read_row = '''(() => {
      let row = document.querySelector(ROW);
      return [row.querySelector('.mass-event-title').textContent,
        row.querySelector('.mass-event-detail').textContent.replace(/\\s+/g, ' ').trim(),
        Array.from(row.querySelectorAll('.cs10e-segments tr'), tr => Array.from(tr.cells, cell => cell.textContent.trim()).join('|'))];
    })()'''
    title, detail, segments = evaluate(browser, session, read_row.replace('ROW', "'.scale-log-row:not(.scale-group-row)[data-reading^=\"cs10e:\"]'"))
    assert title == f'Arms 0.0% · Legs 0.0% · ≈{total:.1f} L water', title
    assert detail == 'CS10E · Impedance ratio Δ −0.001', detail
    assert evaluate(browser, session, 'document.querySelector(".cs10e-baseline-status").textContent') == \
        'CS10E baseline · 1 of 7 morning references'
    assert evaluate(browser, session, f'''document.querySelector('{single_row} .scale-context-badge').textContent''') == 'Pre-workout'
    # A group's body water shows the standard error of its mean; for two readings that is half their gap.
    group_title, _, _ = evaluate(browser, session, read_row.replace('ROW', "'.scale-group-row'"))
    assert group_title == f'Arms 0.0% · Legs 0.0% · ≈{total:.1f} ± 0.0 L water', group_title
    single_total, spread_ok = evaluate(browser, session, '''(() => {
      let records = scaleRecordsForDate(g_view_date);
      let first = g_bluetooth_weigh_ins.find(function findSingleCs10e(reading) { return reading.timestamp == '2026-12-06T07:30:00-06:00'; });
      let second = {...first, ohms:{...first.ohms, T100:42.3}};
      let no_contact = {...first, ohms:{...first.ohms, LH100:0}};
      let total = cs10eBodyWater(first, records);
      let gap = total - cs10eBodyWater(second, records);
      let error_difference = cs10eWaterError([first, second], records) - gap/2;
      return [total, gap > 0.5 && error_difference**2 < 1e-18 &&
        cs10eWaterError([first], records) == null && cs10eBodyWater(no_contact, records) == null];
    })()''')
    assert abs(single_total - total) < 1e-9 and spread_ok, (single_total, total, spread_ok)
    # A group's segments show how far its readings spread: L arm 20 kHz reads 295 and 296 Ω, the rest agree.
    lh20 = (0.5**0.5)/295.5
    _, _, group_segments = evaluate(browser, session, read_row.replace('ROW', "'.scale-group-row'"))
    assert group_segments == ['|20 kHz|100 kHz|vs baseline|CV', f'L arm|296|262|0.0%|±{100*lh20/2**0.5:.1f}%',
                              'R arm|297|262|0.0%|±0.0%', 'Trunk|26.5|22.3|–|±0.0%', 'L leg|270|235|0.0%|±0.0%', 'R leg|269|234|0.0%|±0.0%'], group_segments
    assert evaluate(browser, session, '''document.querySelector('.scale-group-row [id^="cs10e-segments:"] summary').textContent''') == \
        f'Segments · ±{100*lh20/10**0.5:.1f}% CV'
    assert segments == ['|20 kHz|100 kHz|vs baseline', 'L arm|297|262|0.0%', 'R arm|297|262|0.0%',
                        'Trunk|26.5|22.3|–', 'L leg|270|235|0.0%', 'R leg|269|234|0.0%'], segments
    # A single reading joins any group, even the reference one, and the reference follows the group.
    join = f'''(() => {{
      editScaleRow('{single_row}');
      let group_select = document.querySelector('[data-scale-edit="group"]');
      group_select.selectedIndex = 1;
      group_select.dispatchEvent(new Event('change', {{bubbles:true}}));
      document.querySelector('[data-a="scale-reading-save"]').click();
      let joined = scaleRecordsForDate(g_view_date).impedance_reference;
      return joined.reading_count == 3 && joined.timestamp == '2026-12-06T07:05:00-06:00' &&
        document.querySelector('.scale-group-row summary').textContent == 'Mean of 3 CS10E readings' &&
        !document.querySelector('{single_row}');
    }})()'''
    assert evaluate(browser, session, join)
    # Grouped readings stay grouped: their edit card has no reference or group choice.
    assert evaluate(browser, session, '''document.querySelector('.scale-group-row [data-a="scale-reading-edit"]').click();
      let member_card = !document.querySelector('[data-scale-edit="reference"]') && !document.querySelector('[data-scale-edit="group"]');
      g_scale_edit_draft = null;
      render();
      member_card;''')
    # Ignoring a member of the reference group shrinks the reference mean.
    assert evaluate(browser, session, '''document.querySelector('.scale-group-row [data-a="scale-reading-include"]:not([data-include])').click();
      let shrunk = scaleRecordsForDate(g_view_date).impedance_reference;
      let ignored = document.querySelector('#scale-ignored-readings .excluded > span');
      shrunk.reading_count == 2 && document.querySelector('#scale-ignored-readings summary').textContent == 'Ignored Bluetooth readings (1)' &&
        ignored.textContent.includes('CS10E') && getComputedStyle(ignored).textDecorationLine == 'line-through';''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    ignored_timestamp = '2026-12-06T07:05:00-06:00'
    impedance = exportRows(connection, '/api/cs10e-impedance.csv')
    ignored = next(row for row in impedance if row['timestamp'] == ignored_timestamp)
    assert ignored['ignored'] == '1' and ignored['daily_reference'] == '0'
    raw_rows = exportRows(connection, '/api/protein-weigh-ins.csv?raw=1')
    assert next(row for row in raw_rows if row['timestamp'] == ignored_timestamp)['ignored'] == '1'
    assert not any(row['timestamp'] == ignored_timestamp for row in exportRows(connection, '/api/protein-weigh-ins.csv'))
    connection.request('GET', '/api/protein-weigh-ins')
    assert next(row for row in json.load(connection.getresponse()) if row['timestamp'] == ignored_timestamp)['ignored'] == True
    # Bringing it back as the reference, then grouping it, hands the reference to the group.
    assert evaluate(browser, session, '''document.querySelector('#scale-ignored-readings [data-a="scale-reading-include"]').click();
      document.querySelector('[data-a="scale-reference-options"][data-reference="impedance_reference"]').click();
      document.querySelector('.scale-log-row:not(.scale-group-row) [data-a="scale-reference-set"][data-reference="impedance_reference"]').click();
      true;''')
    assert evaluate(browser, session, join)
    # CS10E weights stay out of the evacuation adjustment and the mass ledger.
    assert evaluate(browser, session, '''document.querySelector('[data-a="evacuation-open"]').click();
      let picks = document.querySelectorAll('[data-reading*="cs10e:"] [data-a="evacuation-pick"]').length;
      document.querySelector('[data-a="evacuation-cancel"]').click();
      picks == 0 && hydrationMassLedger(g_view_date, massScaleForDate(g_view_date)).totals.checkpoint_count == 0;''')
    # The baseline uses the earliest seven valid morning references even when entries arrive out of order.
    evaluate(browser, session, '''(() => {
      let reference = scaleRecordsForDate(g_view_date).impedance_reference;
      for (let offset = 41; offset >= 35; --offset)
      {
        let date = shiftDateISO(g_view_date, -offset);
        let ohms = {...reference.ohms, LH100:reference.ohms.LH100*1.01, LF100:reference.ohms.LF100*0.99, T20:reference.ohms.T20 + offset - 35};
        let saved = {...reference, id:'mean:reference-' + offset, date, timestamp:date + 'T07:00', ohms};
        if (offset == 41)
        {
          saved.ohms = null;
          saved.readings = [{...reference.readings[0], ohms}];
        }
        appendScaleRecord(date, 'impedance_reference', saved);
      }
      let date = shiftDateISO(g_view_date, -42);
      appendScaleRecord(date, 'impedance_reference', {...reference, date, timestamp:date + 'T13:00'});
      date = shiftDateISO(g_view_date, -43);
      appendScaleRecord(date, 'impedance_reference', {...reference, date, timestamp:date + 'T06:00', ohms:{...reference.ohms, LH100:0}});
      date = shiftDateISO(g_view_date, -44);
      appendScaleRecord(date, 'impedance_reference', {...reference, date, timestamp:date + 'T01:00', context:'night_reference'});
      render();
    })()''')
    title, detail, segments = evaluate(browser, session, read_row.replace('ROW', "'.scale-group-row'"))
    assert title.startswith('Arms +0.5% · Legs −0.5% · ≈'), title
    assert 'Impedance ratio Δ +0.004' in detail, detail
    assert evaluate(browser, session, 'cs10eFixedBaseline().count') == 7
    assert [row.split('|')[3] for row in segments[1:]] == ['+1.0%', '0.0%', '–', '−1.0%', '0.0%'], segments
    assert evaluate(browser, session, '''(() => {
      let baseline = cs10eFixedBaseline();
      let date = shiftDateISO(g_view_date, 1);
      let reading = scaleRecordsForDate(g_view_date).impedance_reference;
      appendScaleRecord(date, 'impedance_reference', {...reading, date, timestamp:date + 'T07:00', ohms:{...reading.ohms, RF100:450}});
      let after = cs10eFixedBaseline();
      appendScaleRecord(date, 'impedance_reference', null);
      return baseline.ratio == after.ratio && baseline.ohms.RF100 == after.ohms.RF100;
    })()''')
    # Poor contact is flagged, not dropped: zeros, left/right pairs over 30% apart, segments over 30% off the group's median.
    assert evaluate(browser, session, '''(() => {
      let base = scaleRecordsForDate(g_view_date).impedance_reference.ohms;
      let make = (id, changes) => ({id, ohms:{...base, ...changes}});
      let others = [make('a', {}), make('b', {})];
      return [make('x', {}), make('x', {RF20:0}), make('x', {RF20:530}), make('x', {T100:40})]
        .map(reading => cs10eContactProblems(reading, reading.ohms.T100 == 40 ? others.concat([reading]) : []).join());
    })()''') == ['', 'no contact', 'L/R legs differ', 'Trunk off the others']
    assert evaluate(browser, session, '''(() => {
      let reading = g_bluetooth_weigh_ins.find(reading => reading.id.startsWith('cs10e:1796563800:'));
      reading.ohms.RF20 = 530;
      render();
      let group = document.querySelector('.scale-group-row');
      let shown = group.querySelector('.mass-event-detail').textContent.includes('⚠ 1 reading to check') &&
        group.textContent.includes('⚠ check contact: L/R legs differ, R leg off the others');
      reading.ohms.RF20 = 269;
      render();
      return shown && !document.querySelector('.scale-contact-warning');
    })()''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    rows = exportRows(connection, '/api/cs10e-impedance.csv')
    # Every reading in the reference group is flagged; the artifact averages them like the site.
    # The step-on without a measurement has no row.
    assert [(row['daily_reference'], row['context'], row['ignored']) for row in rows] == [
        ('1', '', '0'), ('1', 'test', '0'), ('1', 'pre_workout', '0')]
    assert rows[0]['timestamp'] == '2026-12-06T07:05:00-06:00' and rows[0]['z_20k_la'] == '295.0' and rows[0]['z_100k_tr'] == '22.3'
    weigh_ins = [row for row in exportRows(connection, '/api/protein-weigh-ins.csv') if row['date'] == '2026-12-06']
    assert [(row['scale'], row['source'], row['daily_reference']) for row in weigh_ins] == [
        ('etekcity', 'bluetooth', '1'), ('cs10e', 'bluetooth_average', '0')]
    assert weigh_ins[1]['reading_count'] == '3'
    # Readings split from a group can be grouped again by picking another single reading.
    assert evaluate(browser, session, '''(() => {
      clearScaleReference('impedance_reference');
      document.querySelector('.scale-group-row [data-a="scale-group-split"]').click();
      let singles = () => Array.from(document.querySelectorAll('.scale-log-row:not(.scale-group-row)[data-reading^="cs10e:"]'), row => row.dataset.reading);
      let split = singles().length == 3 && !document.querySelector('.scale-group-row');
      editScaleRow('.scale-log-row[data-reading^="cs10e:1796563800:"]');
      let group_select = document.querySelector('[data-scale-edit="group"]');
      let labels = Array.from(group_select.options, option => option.textContent);
      group_select.value = 'cs10e:1796562300:77.900:';
      group_select.dispatchEvent(new Event('change', {bubbles:true}));
      document.querySelector('[data-a="scale-reading-save"]').click();
      return split && labels.join() == 'None,07:05:00 · 77.90 kg,07:05:40 · 77.90 kg' &&
        document.querySelector('.scale-group-row summary').textContent == 'Mean of 2 CS10E readings' &&
        singles().join() == 'cs10e:1796562340:77.900:';
    })()''')
    # Context badges open the same editor on single readings and automatic or manual means.
    single_row = '.scale-log-row:not(.scale-group-row)[data-reading^="cs10e:1796562340:"]'
    labels = evaluate(browser, session, f'''(() => {{
      function openContext(row)
      {{
        document.querySelector(row + ' [data-a="scale-context-open"]').click();
      }}
      function selectContext(value)
      {{
        let select = document.querySelector('[data-scale-context]');
        select.value = value;
        select.dispatchEvent(new Event('change', {{bubbles:true}}));
      }}
      function saveContext()
      {{
        document.querySelector('[data-a="scale-context-save"]').click();
      }}
      function selectSessionType(value)
      {{
        let select = document.querySelector('[data-scale-session-type]');
        select.value = value;
        select.dispatchEvent(new Event('change', {{bubbles:true}}));
      }}
      let weight = '.scale-log-row[data-reading^="bluetooth:"]';
      let quiet = !document.querySelector(weight + ' .scale-context-badge');
      openContext(weight);
      selectContext('pre_workout');
      document.querySelector('[data-movements="ppu|flr"]').click();
      saveContext();

      let logged = document.querySelector('{single_row} .scale-context-badge').textContent == 'Test';
      openContext('.scale-group-row');
      let select = document.querySelector('[data-scale-context]');
      let group_card = select.parentElement.textContent.startsWith('Context of all 2 readings') &&
        select.value == 'mixed' && document.querySelector('[data-workout-movements]').hidden;
      selectContext('');
      saveContext();
      openContext('.scale-group-row');
      let cleared = document.querySelector('[data-scale-context]').value == '';
      selectContext('post_workout');
      let suggested = Array.from(document.querySelectorAll('[data-workout-movement]:checked'), input => input.value).join('|') == 'ppu|flr';
      document.querySelector('[data-movements="legs"]').click();
      selectSessionType('cardio');
      saveContext();

      document.querySelector('{single_row} .scale-context-badge').click();
      let single_card = document.querySelector('[data-scale-context]').value == 'test' &&
        document.querySelector('[data-workout-movements]').hidden;
      selectContext('pre_workout');
      document.querySelector('[data-movements="ppu|flr"]').click();
      document.querySelector('[data-workout-movement][value="flr"]').click();
      selectSessionType('cardio');
      saveContext();
      let pre_cardio = document.querySelector('{single_row} .scale-context-badge').textContent == 'Pre-workout · Cardio · PPU';
      document.querySelector('{single_row} .scale-context-badge').click();
      selectSessionType('');
      saveContext();
      return {{quiet, logged, group_card, cleared, suggested, single_card, pre_cardio,
        group_label:document.querySelector('.scale-group-row .scale-context-badge').textContent == 'Post-workout · Cardio · Legs',
        single_label:document.querySelector('{single_row} .scale-context-badge').textContent == 'Pre-workout · PPU'}};
    }})()''')
    assert labels and all(labels.values()), labels
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    evaluate(browser, session, '''document.querySelector('.scale-group-row [data-a="scale-reference-set"]').click();''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    rows = exportRows(connection, '/api/cs10e-impedance.csv')
    assert [(row['daily_reference'], row['context'], row['workout_area'], row['workout_movements'], row['session_type']) for row in rows] == [
        ('1', 'post_workout', 'lower_body', 'legs', 'cardio'), ('0', 'pre_workout', 'upper_body', 'ppu', ''),
        ('1', 'post_workout', 'lower_body', 'legs', 'cardio')
    ], rows
    assert evaluate(browser, session, '''(() => {
      let row = '.scale-log-row[data-reading^="bluetooth:"]';
      document.querySelector(row + ' .scale-context-badge').click();
      let select = document.querySelector('[data-scale-context]');
      select.value = 'night_reference';
      select.dispatchEvent(new Event('change', {bubbles:true}));
      let movements_hidden = document.querySelector('[data-workout-movements]').hidden;
      document.querySelector('[data-a="scale-context-save"]').click();
      return movements_hidden && document.querySelector(row + ' .scale-context-badge').textContent == 'Before bed';
    })()''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    weigh_ins = [row for row in exportRows(connection, '/api/protein-weigh-ins.csv') if row['date'] == '2026-12-06']
    assert [(row['scale'], row['source'], row['context'], row['workout_area'], row['workout_movements'], row['session_type']) for row in weigh_ins] == [
        ('etekcity', 'bluetooth', 'night_reference', '', '', ''),
        ('cs10e', 'bluetooth_average', 'post_workout', 'lower_body', 'legs', 'cardio'),
        ('cs10e', 'bluetooth', 'pre_workout', 'upper_body', 'ppu', '')], weigh_ins

    # The open hydration tab picks up a new weigh-in by polling; unchanged polls answer 304.
    connection.request('GET', '/api/protein-weigh-ins')
    response = connection.getresponse()
    response.read()
    etag = response.getheader('ETag')
    connection.request('GET', '/api/protein-weigh-ins', headers={'If-None-Match': etag})
    response = connection.getresponse()
    assert response.status == 304 and response.read() == b''
    evaluate(browser, session, '''g_view_date = '2026-12-07';
      render();''')
    waitFor(browser, session, 'document.querySelector("#mass-event-log") && !document.querySelector("#mass-event-log .scale-log-row")')
    with open(fixture.name + '/impedance_data.csv', 'a', encoding='utf-8') as handle:
        handle.write('1796700600,2026-12-07T21:30:00-06:00,78.400,515\n')
    waitFor(browser, session, 'document.querySelectorAll("#mass-event-log .scale-log-row[data-reading^=\\"bluetooth:\\"]").length == 1')
    bedtime = ['2026-12-08T00:24:00-06:00', '2026-12-08T00:24:30-06:00']
    ids = ['cs10e:' + str(int(datetime.fromisoformat(timestamp).timestamp())) + ':77.900:' for timestamp in bedtime]
    evaluate(browser, session, f'''let ids = {json.dumps(ids)};
      for (let id of ids) appendScaleRecord('2026-12-08', 'group:' + id, 'legacy-bedtime-group');
      appendScaleRecord('2026-12-08', 'context:' + ids[1], 'night_reference');
      appendScaleRecord('2026-12-08', 'clothing:' + ids[1], 250);
      save();''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    with open(fixture.name + '/cs10e_step_ons.csv', 'a', encoding='utf-8') as handle:
        low_weight_time = '2026-12-07T22:15:00-06:00'
        low_weight_seconds = int(datetime.fromisoformat(low_weight_time).timestamp())
        handle.write(f'{low_weight_seconds},{low_weight_time},70.900,,B1,{ohms},,,b1\n')
        for timestamp, context in zip(bedtime, ('night_reference', '')):
            seconds = int(datetime.fromisoformat(timestamp).timestamp())
            handle.write(f'{seconds},{timestamp},77.900,,B1,{ohms},{context},,b1\n')
    evaluate(browser, session, 'refreshBluetoothWeighIns()')
    waitFor(browser, session, '''document.querySelector('.scale-group-row[data-reading="mean:legacy-bedtime-group"]')''')
    assert evaluate(browser, session, f'''(() => {{
      let rows = document.querySelectorAll('.scale-log-row');
      let bedtime = rows[1];
      let earlier_day = rows.length == 2 && bedtime.querySelector('.scale-context-badge').textContent == 'Before bed' &&
        bedtime.querySelector('.mass-event-time').textContent.includes('00:24 · next morning') &&
        scaleRecordsForDate('2026-12-07')['clothing:' + {json.dumps(ids[1])}] == 250;
      g_view_date = '2026-12-08';
      render();
      let next_day_empty = !document.querySelector('.scale-log-row');
      let actualToday = todayISO;
      let actualTimestamp = localLoggingTimestamp;
      todayISO = function testToday() {{ return '2026-12-08'; }};
      localLoggingTimestamp = function testTimestamp() {{ return '2026-12-08T14:00:00.000'; }};
      let opened = startLoggingDay();
      todayISO = actualToday;
      localLoggingTimestamp = actualTimestamp;
      save();
      return earlier_day && next_day_empty && opened && !massScaleForDate('2026-12-08').grouping.visible.length;
    }})()''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    evaluate(browser, session, f'''let earlier_reference = g_bluetooth_weigh_ins.find(reading => reading.id == {json.dumps(ids[0])});
      appendScaleRecord('2026-12-06', 'impedance_reference', earlier_reference);
      save();''')
    waitFor(browser, session, '!readUnsyncedFlag() && !g_sync_in_flight')
    rows = exportRows(connection, '/api/cs10e-impedance.csv')
    assert [(row['date'], row['timestamp'], row['context'], row['daily_reference']) for row in rows[-2:]] == [
        ('2026-12-07', timestamp, 'night_reference', '0') for timestamp in bedtime]
    assert next(row for row in rows if row['timestamp'] == low_weight_time)['ignored'] == '1'
    weigh_ins = [row for row in exportRows(connection, '/api/protein-weigh-ins.csv') if row['date'] == '2026-12-07']
    assert weigh_ins[-1]['reading_count'] == '2' and weigh_ins[-1]['context'] == 'night_reference'
    connection.request('GET', '/api/protein-weigh-ins')
    readings = json.loads(connection.getresponse().read())

    # Restore the browser's full TSV into an empty scale directory.
    evaluate(browser, session, '''document.querySelector('[data-tab="pantry"]').click();
      document.querySelector('[data-a="export-toggle"]').click();
      document.querySelector('[data-f="tsv"]').click();''')
    waitFor(browser, session, 'g_scale_backup_fresh && !g_scale_backup_pending')
    backup = evaluate(browser, session, 'buildBackupTSV().text')
    assert '[scale_readings]\nfile\tunix_timestamp\tiso8601_timestamp\tweight_kg\timpedance_ohms\tcs10e_data\n' in backup
    connection.request('GET', '/api/protein-scale-backup')
    assert all(len(row) == 5 for row in json.load(connection.getresponse()))
    local = tempfile.TemporaryDirectory(prefix='protein-cs10e-restore-')
    atexit.register(local.cleanup)
    _, local_port = harness['startServer'](0, local.name)
    cdp(browser, 'Page.navigate', {'url': f'http://127.0.0.1:{local_port}/protein-loadout.html'}, session)
    waitFor(browser, session, 'navigator.serviceWorker.controller && !g_load_in_flight && !g_sync_in_flight')
    evaluate(browser, session, f'''g_import_text = {json.dumps(backup)};
      parseImportText();
      if (!g_import_pending) throw Error(g_import_status);
      applyReplaceImport();''')
    waitFor(browser, session, '!g_import_pending && !g_scale_restores.length && !g_sync_in_flight && !readUnsyncedFlag()')
    local_connection = http.client.HTTPConnection('127.0.0.1', local_port, timeout=5)
    assert exportRows(local_connection, '/api/cs10e-impedance.csv') == rows
    local_connection.request('GET', '/api/protein-weigh-ins')
    restored_readings = json.load(local_connection.getresponse())
    assert restored_readings == readings
    with open(local.name + '/storage.json', encoding='utf-8') as handle:
        generation = json.load(handle)['protein-restored-scale:v1']
    with open(local.name + '/restored-scale/' + generation + '/cs10e_step_ons.csv', newline='') as handle:
        restored_step_ons = list(csv.reader(handle))
    with open(fixture.name + '/cs10e_step_ons.csv', newline='') as handle:
        assert restored_step_ons == list(csv.reader(handle))
    print('PASS: CS10E grouping, references, body water, context labels, legacy bedtime dates, and CSV and TSV round trips')


if __name__ == '__main__':
    main(sys.argv[1])
