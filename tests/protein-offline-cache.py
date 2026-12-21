"""Run from the repo root with python3 tests/protein-offline-cache.py /path/to/chrome."""

import atexit
import http.client
import http.server
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta


def serve(port, directory):
    server_code = runpy.run_path('shared-server.py')
    handler = server_code['WorkoutHandler']
    handler.do_GET.__globals__['shared_storage_file'] = directory + '/storage.json'
    handler.do_GET.__globals__['scale_csv_directory'] = directory
    original_get = handler.do_GET

    def getFixture(request):
        if request.path == '/protein-loadout.html?slow':
            time.sleep(2)
        if request.path == '/protein-loadout.html?stalled':
            time.sleep(12)
        if request.path == '/api/body-comp-estimates/history' and os.access(directory + '/legacy-estimates', os.F_OK):
            return request.send_error(404)
        if os.access(directory + '/worker-update', os.F_OK):
            if request.path == '/protein-loadout.html':
                return request.send_error(503)
            if request.path == '/protein-service-worker.js':
                script = server_code['readTextFile']('protein-service-worker.js')
                return server_code['writePlainText'](request, 200, script + '\n// Test worker update\n', 'application/javascript')
        original_get(request)

    handler.do_GET = getFixture
    server = http.server.HTTPServer(('127.0.0.1', port), handler)
    print(server.server_port, flush=True)
    server.serve_forever()


def startServer(port, directory):
    process = subprocess.Popen(
        [sys.executable, __file__, '--serve', str(port), directory],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    atexit.register(stopProcess, process)
    return process, int(process.stdout.readline())


def stopProcess(process):
    if process.poll() != None:
        return
    process.terminate()
    process.wait(timeout=5)


def readMessage(browser):
    message = bytearray()
    while True:
        byte = browser.stdout.read(1)
        if byte == b'\0':
            return json.loads(message)
        if not byte:
            raise RuntimeError('Chromium closed the debugging pipe')
        message.extend(byte)


def cdp(browser, method, params=None, session=None):
    command = {'id':1, 'method':method, 'params':params or {}}
    if session:
        command['sessionId'] = session
    browser.stdin.write(json.dumps(command).encode() + b'\0')
    browser.stdin.flush()
    while True:
        reply = readMessage(browser)
        if reply.get('id') == 1:
            return reply


def evaluate(browser, session, expression):
    reply = cdp(browser, 'Runtime.evaluate', {'expression':expression, 'returnByValue':True}, session)
    return reply.get('result', {}).get('result', {}).get('value')


def waitFor(browser, session, expression):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if evaluate(browser, session, f'Boolean({expression})'):
            return
        time.sleep(0.1)
    raise AssertionError(expression)


def main(chrome):
    fixture = tempfile.TemporaryDirectory(prefix='protein-offline-test-')
    atexit.register(fixture.cleanup)
    date = (datetime.now() - timedelta(hours=1)).date()
    first_date = (date - timedelta(days=2)).isoformat()
    next_date = (date + timedelta(days=1)).isoformat()
    estimates = {
        'version':1, 'model':'steps', 'as_of':date.isoformat(), 'updated_at':next_date + 'T01:00:00Z',
        'maintenance_kcal':{'value':2400, 'sd':37},
        'kcal_per_1000_steps':{'value':50, 'sd':16},
        'training_kcal_per_min':{'value':10, 'sd':7},
        'ebike':{'kcal_per_kg_min':0.05, 'kcal_per_min':4, 'reference_mass_kg':75},
        'baseline':{'steps':9000, 'ebike_minutes':0, 'training_minutes':10},
        'averages':{'steps':10000, 'ebike_minutes':10, 'training_minutes':20},
        'tissue':{'kg':75, 'kg_per_week_14d':-0.34}
    }
    first_estimates = dict(estimates, as_of=first_date, updated_at=first_date + 'T18:00:00Z',
                          maintenance_kcal={'value':2300, 'sd':37})
    burn_history = [None]*30
    burn_history[20] = 2300
    burn_history[27:30] = [2015, 2207, 999]
    daily_totals = {
        'version':1, 'model':'steps', 'first_date':(date - timedelta(days=29)).isoformat(), 'as_of':date.isoformat(),
        'updated_at':estimates['updated_at'], 'days':30, 'burn_kcal':burn_history,
        'maintenance_kcal':[2100]*30, 'burn_sd':[40]*30, 'maintenance_sd':[30]*30
    }
    handle = open(fixture.name + '/storage.json', 'w', encoding='utf-8')
    json.dump({
        'body-comp-estimates:v1':first_estimates,
        'body-comp-estimates-history:v1':{first_date:first_estimates}
    }, handle)
    handle.close()
    server, port = startServer(0, fixture.name)
    url = f'http://127.0.0.1:{port}/protein-loadout.html'
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    history_path = '/api/body-comp-estimates/history'
    estimates_path = '/api/storage?key=body-comp-estimates%3Av1'
    daily_path = '/api/storage?key=body-comp-estimates-history%3Av1'
    connection.request('GET', history_path)
    assert json.load(connection.getresponse()) == {first_date:first_estimates}
    connection.request('POST', daily_path, json.dumps(daily_totals), {'Content-Type':'application/json'})
    assert json.load(connection.getresponse())['ok']
    stale_estimates = dict(estimates, updated_at=date.isoformat() + 'T18:00:00Z',
                           maintenance_kcal={'value':2350, 'sd':37})
    for snapshot in [stale_estimates, estimates, stale_estimates]:
        connection.request('POST', estimates_path, json.dumps(snapshot), {'Content-Type':'application/json'})
        assert json.load(connection.getresponse())['ok']
    connection.request('GET', history_path)
    assert json.load(connection.getresponse()) == {first_date:first_estimates, date.isoformat():estimates}
    connection.request('GET', daily_path)
    assert json.loads(json.load(connection.getresponse())['value']) == daily_totals
    connection.close()
    # A backup's desktop estimates fill what the Pi lacks; newer copies on the Pi stay.
    server_code = runpy.run_path('shared-server.py')
    older_totals = dict(daily_totals, updated_at=first_date + 'T00:00:00Z', maintenance_kcal=[1]*30)
    restored = {'body-comp-model-snapshots:v1':{date.isoformat():estimates}, 'body-comp-estimates-history:v1':daily_totals,
                'body-comp-estimates:v1':estimates}
    server_code['restoreBodyComp'](restored, {'daily_totals':older_totals,
                                              'model_snapshots':{first_date:first_estimates, date.isoformat():stale_estimates}})
    assert restored == {'body-comp-model-snapshots:v1':{first_date:first_estimates, date.isoformat():estimates},
                        'body-comp-estimates-history:v1':daily_totals, 'body-comp-estimates:v1':estimates}, restored
    empty = {}
    server_code['restoreBodyComp'](empty, {'daily_totals':daily_totals,
                                           'model_snapshots':{first_date:first_estimates, date.isoformat():estimates}})
    assert empty == restored, empty
    assert not server_code['validBodyCompRestore']({'model_snapshots':{first_date:{'version':1, 'updated_at':'bad'}}})
    open(fixture.name + '/legacy-estimates', 'w', encoding='utf-8').close()
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome,
        '--headless=new', '--disable-gpu', '--no-sandbox', '--remote-debugging-pipe',
        '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(stopProcess, browser)
    target = cdp(browser, 'Target.createTarget', {'url':'about:blank'})['result']['targetId']
    session = cdp(browser, 'Target.attachToTarget', {'targetId':target, 'flatten':True})['result']['sessionId']
    cdp(browser, 'Page.navigate', {'url':url}, session)
    waitFor(browser, session, 'navigator.serviceWorker.controller && document.querySelector(".site-version")')
    version = evaluate(browser, session, 'PROTEIN_VERSION')
    assert evaluate(browser, session, 'localStorage.getItem(PROTEIN_HIGHEST_VERSION_KEY)') == version
    waitFor(browser, session, 'document.querySelector(".body-comp-day-estimate").textContent.includes("Estimated burn 2290")')
    os.remove(fixture.name + '/legacy-estimates')
    evaluate(browser, session, 'refreshBodyCompEstimates()')
    waitFor(browser, session, 'document.querySelector(".body-comp-day-estimate").textContent.includes("Estimated burn 2340")')
    waitFor(browser, session, 'historicalBurnKcalText(shiftDateISO(todayISO(), -1)) == "2207"')
    assert evaluate(browser, session, '''massBurnKcalText(shiftDateISO(todayISO(), -3)) == '—';''')
    assert evaluate(browser, session, '''let pantry_estimate = document.querySelector('.body-comp-day-estimate');
      let pantry_values = pantry_estimate.querySelectorAll('.trends-kcal');
      pantry_estimate.textContent.trim().endsWith('Estimated burn 2340') && pantry_values.length == 2 &&
      pantry_values[1].textContent == '2340' && getComputedStyle(pantry_values[1]).color != getComputedStyle(pantry_estimate).color;''')
    assert evaluate(browser, session, '''g_view_date = shiftDateISO(todayISO(), -3); render();
      document.querySelector('#pantry-nutrition-summary .body-comp-day-estimate').textContent == 'Estimated burn —';''')
    assert evaluate(browser, session, '''projectedStepsForToday(4000, 10000, new Date(2026, 10, 29, 9)) == 10000 &&
      projectedStepsForToday(4000, 10000, new Date(2026, 10, 29, 16)) == 7000 &&
      projectedStepsForToday(4000, 10000, new Date(2026, 10, 29, 22)) == 4000 &&
      projectedStepsForToday(12000, 10000, new Date(2026, 10, 29, 9)) == 12000;''')

    cdp(browser, 'Page.navigate', {'url':url + '?slow'}, session)
    waitFor(browser, session, 'location.search == "?slow" && document.querySelector(".site-version")')
    assert evaluate(browser, session, '!document.querySelector(".cached-version-status")'), 'slow live refresh uses the Pi response'

    waitFor(browser, session, '!g_load_in_flight && !g_sync_in_flight')
    evaluate(browser, session, '''document.querySelector('[data-tab="mass"]').click();
      let previous_date = shiftDateISO(todayISO(), -1);
      g_daily_activity[previous_date] = {steps:6000, ebike_minutes:15, training_minutes:12};
      g_mass_events[previous_date] = [{id:'prior-checkpoint', event_type:'checkpoint_weight', body_mass_kg:80}];
      g_log[previous_date] = [{id:'prior-intake', item_key:'custom', kcal:1560}];
      g_log[shiftDateISO(todayISO(), -2)] = [{id:'weekly-intake', item_key:'custom', kcal:1938}];
      g_log[shiftDateISO(todayISO(), -9)] = [{id:'monthly-intake', item_key:'custom', kcal:1530}];
      g_mass_events[todayISO()] = [
        {id:'morning', event_type:'checkpoint_weight', body_mass_kg:76},
        {id:'midday', event_type:'checkpoint_weight', body_mass_kg:82},
        {id:'evening', event_type:'checkpoint_weight', body_mass_kg:80},
        {id:'deleted', event_type:'checkpoint_weight', body_mass_kg:110, delete_count:1},
        {id:'other', event_type:'post_meal_weight', body_mass_kg:95}
      ];
      let ride_input = document.querySelector('[data-dailyactivity="ebike_minutes"]');
      ride_input.value = '20';
      ride_input.dispatchEvent(new Event('input', {bubbles:true}));
      let training_input = document.querySelector('[data-dailyactivity="training_minutes"]');
      training_input.value = '7.4';
      training_input.dispatchEvent(new Event('input', {bubbles:true}));
      let area_select = document.querySelector('[data-dailyactivity="training_area"]');
      area_select.value = 'lower_body';
      area_select.dispatchEvent(new Event('input', {bubbles:true}));''')
    assert evaluate(browser, session, '''document.querySelector('.mass-summary-top [data-mass-burn-date]').textContent == '2507';''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="date-prev"]').click();
      document.querySelector('.mass-summary-top [data-mass-burn-date]').textContent == '2207 (-84 g; W:-0.09 kg; M:-0.2 kg)' &&
      document.querySelector('.mass-daily-table [data-mass-burn-date="' + g_view_date + '"]').textContent == '2207 (-84 g; W:-0.09 kg; M:-0.2 kg)';''')
    evaluate(browser, session, '''document.querySelector('[data-a="date-next"]').click();''')
    waitFor(browser, session, 'dailyActivityForDate(todayISO()).training_minutes == 7.5 && !readUnsyncedFlag() && g_input_save_timer == null')
    assert evaluate(browser, session, '''g_scoop_items.push({key:'backup-recipe', name:'Backup recipe', yield_g:100,
        ingredients:[{item_key:'optional', grams:0}, {item_key:'used', grams:40}]});
      let recipe = parseBackupTSV(buildBackupTSV().text).payload.scoop_items.find(item => item.key == 'backup-recipe');
      g_scoop_items.pop();
      JSON.stringify(recipe.ingredients) == '[{"item_key":"optional","grams":0},{"item_key":"used","grams":40}]';''')
    assert evaluate(browser, session, '''let activity = parseBackupTSV(buildBackupTSV().text).payload.daily_activity[todayISO()];
      activity.training_minutes == 7.5 && activity.training_area == 'lower_body' &&
      document.querySelector('[data-dailyactivity-summary="training_minutes"]').textContent == '7.5 min · lower body';''')
    assert evaluate(browser, session, '''document.querySelector('[data-tab="pantry"]').click();
      document.querySelector('#pantry-nutrition-summary .body-comp-day-estimate').textContent.trim().endsWith('Estimated burn 2500');''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="date-prev"]').click();
      document.querySelector('#pantry-nutrition-summary .body-comp-day-estimate').textContent.trim() == 'Estimated burn 2200 (-84 g; W:-0.09 kg; M:-0.2 kg)';''')
    assert evaluate(browser, session, '''let prior_intake = g_log[g_view_date][0];
      prior_intake.kcal = 2284;
      let surplus = historicalFatChangeSuffix(g_view_date);
      prior_intake.kcal = 2207;
      let even = historicalFatChangeSuffix(g_view_date);
      prior_intake.kcal = 1560;
      surplus == ' (+10 g; W:—; M:-0.1 kg)' && even == ' (—; W:-0.01 kg; M:-0.1 kg)';''')
    evaluate(browser, session, '''document.querySelector('[data-a="date-next"]').click();''')
    assert evaluate(browser, session, '''document.querySelector('[data-tab="trends"]').click();
      let estimate_details = document.getElementById('trends-estimates').textContent;
      estimate_details.includes('123 /½hr') && estimate_details.includes('50 ± 16 /kstep') &&
      estimate_details.includes('60 ± 42 /6 min');''')
    assert evaluate(browser, session, '''let energy_card = document.querySelector('#trends-estimates .trends-card');
      let energy_value = energy_card.querySelector('dd > .trends-kcal');
      let energy_color = getComputedStyle(energy_value).color;
      energy_card.querySelectorAll('dd > .trends-kcal').length == 4 &&
      energy_color == getComputedStyle(energy_card.nextElementSibling.querySelector('dd.trends-kcal')).color &&
      energy_color != getComputedStyle(energy_value.parentElement).color;''')

    open(fixture.name + '/worker-update', 'w', encoding='utf-8').close()
    evaluate(browser, session, '''window.oldWorker = navigator.serviceWorker.controller;
      navigator.serviceWorker.addEventListener('controllerchange', function recordWorkerUpdate()
      {
        window.workerUpdated = navigator.serviceWorker.controller != window.oldWorker;
      });''')
    cdp(browser, 'ServiceWorker.enable', {}, session)
    reply = cdp(browser, 'ServiceWorker.updateRegistration', {'scopeURL':f'http://127.0.0.1:{port}/'}, session)
    assert 'error' not in reply, reply
    waitFor(browser, session, 'window.workerUpdated')
    os.remove(fixture.name + '/worker-update')
    stopProcess(server)
    tab_before_reload = evaluate(browser, session, 'g_active_tab')
    cdp(browser, 'Page.reload', {}, session)
    waitFor(browser, session, 'document.querySelector(".cached-version-status")')
    # A reload comes back to the tab that was open.
    assert evaluate(browser, session, 'g_active_tab') == tab_before_reload, tab_before_reload
    evaluate(browser, session, 'document.querySelector(\'[data-a="tab-open"][data-tab="pantry"]\').click(); true')
    assert evaluate(browser, session, 'document.querySelector(".cached-version-status").textContent.includes("Matches the newest version")')
    assert evaluate(browser, session, '''quickLogIcon({key:'apple-juice-test', name:'  APPLE JUICE  '}) == '🧃' &&
      quickLogIcon({key:'mw8d4n5iwo6qr8', name:'Kvas barley protein'}) == '🥤' &&
      quickLogIcon({key:'orange-test', name:'Navel orange'}) == '🍊' &&
      quickLogIcon({key:'unmatched-test', name:'Special mix'}) == '🍽️';''')
    assert evaluate(browser, session, 'getComputedStyle(document.body,"::before").borderTopStyle') == 'dashed'
    assert evaluate(browser, session, 'getComputedStyle(document.body,"::before").borderTopColor') == 'rgb(203, 187, 127)'
    assert evaluate(browser, session, '''document.querySelector('.body-comp-day-estimate').textContent.trim().endsWith('Estimated burn 2500');''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="export-toggle"]').click();
      document.querySelector('[data-a="export-fmt"][data-f="tsv"]').click();
      let tsv_backup = document.querySelector('.exp-out').value;
      let backup_payload = parseBackupTSV(tsv_backup).payload;
      backup_payload.daily_activity[todayISO()].training_minutes == 7.5 &&
      backup_payload.desktop_estimates.daily_totals.maintenance_kcal[1] == 2100 &&
      backup_payload.desktop_estimates.model_date == todayISO() &&
      backup_payload.desktop_estimates.model_snapshot.maintenance_kcal.value == 2400 &&
      backup_payload.desktop_estimates.model_snapshots[todayISO()].maintenance_kcal.value == 2400;''')
    assert evaluate(browser, session, '''g_body_comp_history = {};
      g_body_comp_daily_totals = null;
      saveLocalText(BODY_COMP_HISTORY_KEY, null);
      saveLocalText(BODY_COMP_DAILY_CACHE_KEY, null);
      setDailyActivityField(todayISO(), 'training_minutes', '8');
      document.querySelector('[data-a="import-toggle"]').click();
      g_import_text = tsv_backup;
      parseImportText();
      if (!g_import_pending) throw Error('could not parse full backup');
      let preview = document.querySelector('.import-preview').textContent;
      if (!preview.includes('training entries 1 updated') || !preview.includes('30 days · will restore')
          || !preview.includes(todayISO() + ' · will restore')) throw Error('estimate or training changes missing from preview');
      applyMergeImport();
      if (readLocalJson(BODY_COMP_DAILY_CACHE_KEY).maintenance_kcal[1] != 2100) throw Error('missing restored maintenance');
      if (historicalBurnKcalText(shiftDateISO(todayISO(), -1)) != '2207') throw Error('missing restored historical burn');
      if (readLocalJson(BODY_COMP_HISTORY_KEY)[todayISO()].maintenance_kcal.value != 2400) throw Error('missing restored model');
      if (!g_body_comp_restore?.model_snapshots[todayISO()]) throw Error('desktop estimates not queued for the Pi');
      document.querySelector('.body-comp-day-estimate').textContent.trim().endsWith('Estimated burn 2500');''')
    assert evaluate(browser, session, '''g_import_pending = {daily_activity:{[todayISO()]:{ebike_minutes:20}}};
      let legacy_preview = renderImportPreview('merge');
      if (!legacy_preview.includes('absent from backup')) throw Error('missing absent-estimate status');
      applyMergeImport();
      dailyActivityForDate(todayISO()).training_minutes == 7.5;''')
    assert evaluate(browser, session, '''document.querySelector('[data-tab="mass"]').click();
      document.querySelector('[data-dailyactivity="training_minutes"]').value == '7.5';''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="date-prev"]').click();
      document.querySelector('.mass-summary-top [data-mass-burn-date]').textContent == '2207 (-84 g; W:-0.09 kg; M:-0.2 kg)';''')
    assert evaluate(browser, session, '''document.querySelector('[data-a="admin-toggle"]').click();
      let past_steps = document.querySelector('[data-dailyactivity="steps"]');
      past_steps.value = '7000';
      past_steps.dispatchEvent(new Event('input', {bubbles:true}));
      if (historicalBurnKcalText(g_view_date) != '2257') throw Error('first step correction');
      past_steps.value = '8000';
      past_steps.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('.mass-summary-top [data-mass-burn-date]').textContent.startsWith('2307 (-97 g;');''')
    assert evaluate(browser, session, '''let past_training = document.querySelector('[data-dailyactivity="training_minutes"]');
      past_training.value = '';
      past_training.dispatchEvent(new Event('input', {bubbles:true}));
      if (historicalBurnKcalText(g_view_date) != '2187') throw Error('clearing historical training');
      past_training.value = '16.4';
      past_training.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('.mass-summary-top [data-mass-burn-date]').textContent.startsWith('2352 (-103 g;');''')
    assert evaluate(browser, session, '''document.querySelector('[data-tab="pantry"]').click();
      let adjusted_activity = parseBackupTSV(buildBackupTSV().text).payload.daily_activity[g_view_date];
      document.querySelector('.body-comp-day-estimate').textContent.trim().startsWith('Estimated burn 2350 (-103 g;') &&
      adjusted_activity.steps_burn_adjustment.baseline_steps == 6000 &&
      adjusted_activity.training_burn_adjustment.baseline_minutes == 12;''')
    assert evaluate(browser, session, '''let saved_desktop_totals = g_body_comp_daily_totals;
      g_body_comp_daily_totals = {...saved_desktop_totals, updated_at:'2099-01-01T00:00:00Z'};
      let new_archive_burn = historicalBurnKcalText(g_view_date);
      g_body_comp_daily_totals = saved_desktop_totals;
      new_archive_burn == '2207';''')
    evaluate(browser, session, '''document.querySelector('[data-tab="mass"]').click();''')
    evaluate(browser, session, '''document.querySelector('[data-a="date-next"]').click();''')
    evaluate(browser, session, '''let cleared_training_input = document.querySelector('[data-dailyactivity="training_minutes"]');
      cleared_training_input.value = '';
      cleared_training_input.dispatchEvent(new Event('input', {bubbles:true}));
      let offline_ride = document.querySelector('[data-dailyactivity="ebike_minutes"]');
      offline_ride.value = '0';
      offline_ride.dispatchEvent(new Event('input', {bubbles:true}));''')
    waitFor(browser, session, 'readUnsyncedFlag() && g_input_save_timer == null')
    new_version = '2099-01-01T00:00:00-06:00'
    evaluate(browser, session, f'localStorage.setItem(PROTEIN_HIGHEST_VERSION_KEY, {json.dumps(new_version)})')
    evaluate(browser, session, '''g_scoop_add_draft = {
        name:'Offline test tea', barcode:'', brand:'', scoop_g:'100', volume:'',
        tags:'', macro_mode:'serving', macro_protein:'0', macro_kcal:'0', water_content:'100'
    }; saveAddItemDraft();''')
    assert evaluate(browser, session, 'readUnsyncedFlag() && g_scoop_items.some(item => item.name == "Offline test tea")')
    evaluate(browser, session, 'window.beforeOfflineRefresh = true')
    cdp(browser, 'Page.reload', {}, session)
    waitFor(browser, session, '!window.beforeOfflineRefresh && document.querySelector(".cached-version-status") && g_scoop_items.some(item => item.name == "Offline test tea")')
    banner = evaluate(browser, session, 'document.querySelector(".cached-version-status").textContent')
    assert version in banner and new_version in banner and 'newer version was seen' in banner
    assert evaluate(browser, session, 'g_active_tab') == 'mass'
    evaluate(browser, session, 'document.querySelector(\'[data-a="tab-open"][data-tab="pantry"]\').click(); true')
    assert evaluate(browser, session, '''document.querySelector('.body-comp-day-estimate').textContent.trim().endsWith('Estimated burn 2340');''')
    assert evaluate(browser, session, '''historicalBurnKcalText(shiftDateISO(todayISO(), -1)) == '2352';''')
    assert evaluate(browser, session, '''document.querySelector('[data-tab="mass"]').click();
      document.querySelector('[data-dailyactivity="training_minutes"]').value == '';''')

    startServer(port, fixture.name)
    cdp(browser, 'Page.reload', {}, session)
    waitFor(browser, session, 'document.querySelector(".site-version") && !isCachedProteinPage() && !readUnsyncedFlag()')
    handle = open(fixture.name + '/storage.json', encoding='utf-8')
    data = json.load(handle)
    handle.close()
    assert any(item['name'] == 'Offline test tea' for item in data['protein-loadout:v1']['scoop_items'])
    # The desktop estimates restored while offline reach the Pi after the reload; its copies were as new.
    assert evaluate(browser, session, 'g_body_comp_restore == null')
    assert 'body_comp_restore' not in data['protein-loadout:v1']
    assert data['body-comp-model-snapshots:v1'] == {first_date:first_estimates, date.isoformat():estimates}
    assert data['body-comp-estimates-history:v1'] == daily_totals
    date = evaluate(browser, session, 'todayISO()')
    assert data['protein-loadout:v1']['daily_activity'][date]['training_minutes'] == None
    assert data['protein-loadout:v1']['daily_activity'][date]['ebike_minutes_entered']
    previous_date = evaluate(browser, session, 'shiftDateISO(todayISO(), -1)')
    assert data['protein-loadout:v1']['daily_activity'][previous_date]['steps'] == 8000
    assert data['protein-loadout:v1']['daily_activity'][previous_date]['steps_burn_adjustment']['baseline_steps'] == 6000
    assert data['protein-loadout:v1']['daily_activity'][previous_date]['training_minutes'] == 16.5
    assert data['protein-loadout:v1']['daily_activity'][previous_date]['training_burn_adjustment']['baseline_minutes'] == 12
    print('PASS: slow live navigation, cache retention across worker updates, offline refresh, version warning, local save and Pi sync on reconnect')


if __name__ == '__main__':
    if sys.argv[1] == '--serve':
        serve(int(sys.argv[2]), sys.argv[3])
    else:
        main(sys.argv[1])
