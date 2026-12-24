"""Run from the repo root with python3 tests/protein-containers.py /path/to/chrome."""

import atexit
import http.server
import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading
import time


fixture = tempfile.TemporaryDirectory(prefix='protein-container-test-')
atexit.register(fixture.cleanup)
os.environ['ARBOLEAF_STATE_DIR'] = fixture.name + '/arboleaf'
sys.path.insert(0, 'src/arboleaf')
import containers
import desk_water
import water


scale = {'connected': False}


def settleScale(*weights):
    now = time.time()
    history = []
    start = now - 10*len(weights)
    for grams in weights:
        history.append({'start': start, 'end': start + 5, 'mean': grams, 'sd': 0})
        start += 10
    history[-1]['end'] = now
    scale.update({'connected': True, 'history': history, 'live_values': [{'time': now, 'unit': 'g', 'flags': 8}]})


def readScale():
    return scale


desk_requests = []


def answerContainers(handler):
    body = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
    if handler.path == '/api/desk-water':
        desk_requests.append(body)
        code, reply = desk_water.applyWaterControl(body, readScale)
    else:
        code, reply = containers.applyContainerControl(body, readScale)
    text = json.dumps(reply).encode()
    handler.send_response(code)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(text)))
    handler.end_headers()
    handler.wfile.write(text)


def quiet(handler, *arguments):
    return


# The standard-library HTTP server requires a handler subclass; it stands in for the Pi dashboard.
class FakeDashboard(http.server.BaseHTTPRequestHandler):
    do_POST = answerContainers
    log_message = quiet


def main(chrome):
    dashboard = http.server.HTTPServer(('127.0.0.1', 0), FakeDashboard)
    threading.Thread(target=dashboard.serve_forever, daemon=True).start()
    os.environ['ARBOLEAF_DASHBOARD_PORT'] = str(dashboard.server_address[1])
    harness = runpy.run_path('tests/protein-offline-cache.py')
    cdp = harness['cdp']
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    items = [{'key':'oats1', 'name':'Oats', 'scoop_g':40, 'protein_g':5, 'kcal':150, 'tags':[]},
             {'key':'rice1', 'name':'Rice', 'scoop_g':50, 'protein_g':3, 'kcal':180, 'tags':[]}]
    handle = open(fixture.name + '/storage.json', 'w', encoding='utf-8')
    json.dump({'protein-loadout:v1':{'foods':[], 'scoop_items':items, 'log':{}}}, handle)
    handle.close()
    server, port = harness['startServer'](0, fixture.name)
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = cdp(browser, 'Target.createTarget', {'url':'about:blank'})['result']['targetId']
    session = cdp(browser, 'Target.attachToTarget', {'targetId':target, 'flatten':True})['result']['sessionId']
    cdp(browser, 'Page.navigate', {'url':f'http://127.0.0.1:{port}/protein-loadout.html'}, session)
    waitFor(browser, session, '!g_load_in_flight && !g_sync_in_flight && !g_container_request')
    assert evaluate(browser, session, '''(function installTestReader()
    {
      window.NDEFReader = function TestNdefReader()
      {
        let reader = new EventTarget();
        reader.scan = function testScan()
        {
          return {then:function testScanReady(done) { done(); }};
        };
        window.test_nfc = reader;
        return reader;
      };
      window.confirm = function testConfirm() { return true; };
      window.tapTestTag = function tapTestTag(serial)
      {
        g_container_last_tag = '';
        let event = new Event('reading');
        event.serialNumber = serial;
        test_nfc.dispatchEvent(event);
      };
      return !g_nfc_scan && g_containers.length == 0;
    })()''')

    # The edit panel beside the name pairs a new tag without weighing it.
    evaluate(browser, session, '''document.querySelector('[data-a="scoop-edit-open"][data-key="oats1"]').click()''')
    assert evaluate(browser, session, 'g_nfc_scan.mode == "container" && Boolean(document.getElementById("container-pair-controls"))')
    evaluate(browser, session, 'tapTestTag("04:AA:10")')
    waitFor(browser, session, '''g_container_tap && g_container_tap.mode == "unpaired" &&
      document.getElementById('container-pair-controls').textContent.includes('New tag for Oats') &&
      !document.querySelector('[data-a="container-pick"]')''')
    settleScale(0.0, 612.0)
    evaluate(browser, session, '''(function pairTestTag()
    {
      let note = document.getElementById('container-note');
      note.value = 'IKEA jar';
      note.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('[data-a="container-pair"]').click();
    })()''')
    waitFor(browser, session, 'g_container_tap.mode == "recorded" && !g_container_request')
    first = evaluate(browser, session, 'g_container_tap.reading_id')
    assert evaluate(browser, session, '''document.querySelector('#container-pair-controls .container-line').innerText.includes('Oats (IKEA jar)\\n612.0 g with container @')''')
    # A paired tag scanned in the edit panel is only identified.
    evaluate(browser, session, 'tapTestTag("04:aa:10")')
    waitFor(browser, session, '''!g_container_request && g_container_tap.mode == "paired" &&
      document.getElementById('container-pair-controls').textContent.includes('already paired with Oats (IKEA jar)')''')
    evaluate(browser, session, 'cancelScoopEdit()')
    assert evaluate(browser, session, '!g_nfc_scan')

    # With no panel open, a paired tag opens the item's logged-amount panel and weighs it there.
    settleScale(0.0, 612.0)
    evaluate(browser, session, 'g_container_last_tag = ""; receiveTagForContainers("04:aa:10")')
    waitFor(browser, session, '''!g_container_request && g_scale_item_key == "oats1" && g_nfc_scan.mode == "container" &&
      g_container_tap.reading_id != ''' + json.dumps(first) + ''' &&
      Boolean(document.querySelector('#container-weigh-controls [data-a="container-void"]'))''')
    first = evaluate(browser, session, 'g_container_tap.reading_id')
    evaluate(browser, session, 'tapTestTag("04:aa:10")')
    waitFor(browser, session, '!g_container_request')
    assert evaluate(browser, session, 'g_container_tap.reading_id') == first

    # A desk-water tag scanned with the panel open still goes to desk water.
    water.writeWaterJson(f'{water.state_dir}/water-containers.json', {'13:c7:9a:1f': 'Desk bottle'})
    water.writeWaterJson(desk_water.bottles_path, {'13:c7:9a:1f': {'empty_g': 300, 'full_ml': 600}})
    evaluate(browser, session, 'tapTestTag("13:C7:9A:1F")')
    waitFor(browser, session, '!g_container_request && !g_desk_water_request && g_container_tap.mode == "desk_water"')
    assert {'action': 'tap', 'tag': '13:c7:9a:1f'} in [{'action': body.get('action'), 'tag': body.get('tag')} for body in desk_requests], desk_requests
    assert evaluate(browser, session, 'g_desk_water_state.tag == "13:c7:9a:1f"')
    # The water drop brings the NFC controls at the top of the page into view.
    evaluate(browser, session, 'window.scrollTo(0, document.body.scrollHeight); document.getElementById("desk-water-drop").click()')
    assert evaluate(browser, session, 'Math.abs(document.getElementById("desk-water-controls").getBoundingClientRect().top - 8) < 2 || window.scrollY == 0')
    evaluate(browser, session, 'tapTestTag("04:aa:10")')
    waitFor(browser, session, '!g_container_request && g_container_tap.mode == "recorded"')
    first = evaluate(browser, session, 'g_container_tap.reading_id')

    # A scan before the weight settles retries by itself until the reading is recorded.
    now = time.time()
    scale['history'] = [{'start': now - 20, 'end': now - 15, 'mean': 0.0, 'sd': 0}, {'start': now - 1, 'end': now, 'mean': 570.5, 'sd': 0}]
    scale['live_values'] = [{'time': now, 'unit': 'g', 'flags': 8}]
    evaluate(browser, session, 'tapTestTag("04:aa:10")')
    waitFor(browser, session, 'g_container_tap.mode == "settling"')
    settleScale(0.0, 570.5)
    waitFor(browser, session, '!g_container_request && g_container_tap.mode == "recorded" && g_container_tap.reading_id != ' + json.dumps(first))
    assert evaluate(browser, session, '''document.querySelector('#container-weigh-controls .container-line').innerText.includes('570.5 g with container @') &&
      document.querySelector('#container-weigh-controls .container-line').innerText.includes('\\n-41.5 g since ') &&
      document.querySelector('#container-weigh-controls .container-used').textContent == '-41.5 g' &&
      !document.querySelector('#container-weigh-controls .container-line').innerText.includes(todayISO())''')
    evaluate(browser, session, '''document.querySelector('[data-a="container-void"]').click()''')
    waitFor(browser, session, '!g_container_request && g_container_tap.message == "Reading voided."')
    assert evaluate(browser, session, '''document.querySelector('#container-weigh-controls .container-line').textContent.includes('612.0 g with container')''')
    settleScale(0.0, 570.5)
    evaluate(browser, session, 'tapTestTag("04:aa:10")')
    waitFor(browser, session, '!g_container_request && Boolean(document.querySelector("[data-a=container-empty-weight]"))')
    evaluate(browser, session, '''document.querySelector('[data-a="container-empty-weight"]').click()''')
    waitFor(browser, session, '!g_container_request && g_containers[0].empty_g == 570.5')

    # Closing the panel stops the scan; the Inventory tab lists the container.
    evaluate(browser, session, '''document.querySelector('[data-a="scoop-scale-close"]').click()''')
    assert evaluate(browser, session, '!g_nfc_scan && !document.getElementById("container-inventory")')
    # A panel draft that is not on screen leaves tags with desk water.
    evaluate(browser, session, 'openScaleEdit("oats1", "hidden-test-context")')
    assert evaluate(browser, session, 'Boolean(g_scale_draft) && !document.getElementById("container-weigh-controls") && !g_nfc_scan')
    evaluate(browser, session, 'startNfcScan("desk"); g_desk_water_last_tag = ""')
    waitFor(browser, session, 'g_nfc_scan.mode == "desk" && !g_desk_water_request')
    evaluate(browser, session, 'render()')
    assert evaluate(browser, session, 'g_nfc_scan.mode == "desk"')
    del desk_requests[:]
    evaluate(browser, session, 'tapTestTag("13:c7:9a:1f")')
    waitFor(browser, session, '!g_desk_water_request && !g_container_request')
    assert [body.get('action') for body in desk_requests] == ['tap'], desk_requests
    evaluate(browser, session, 'closeScaleEdit(); stopNfcScan(""); saveLocalText(DESK_WATER_NFC_KEY, null)')
    evaluate(browser, session, '''document.querySelector('[data-a="tab-open"][data-tab="inventory"]').click()''')
    waitFor(browser, session, '''!g_container_request &&
      document.getElementById('container-inventory').innerText.includes('Oats (IKEA jar)\\n0.0 g net @')''')

    # Inventory pairs a new tag: the pantry rows offer themselves, then the item returns to Inventory.
    evaluate(browser, session, '''document.querySelector('[data-a="container-listen"]').click()''')
    assert evaluate(browser, session, 'g_container_listen && g_nfc_scan.mode == "container"')
    evaluate(browser, session, 'tapTestTag("04:aa:10")')
    waitFor(browser, session, '''!g_container_request && !g_container_pairing &&
      document.getElementById('container-inventory').textContent.includes('already paired with Oats (IKEA jar)')''')
    evaluate(browser, session, '''document.querySelector('[data-a="container-listen"]').click()''')
    evaluate(browser, session, 'tapTestTag("04:bb:20")')
    waitFor(browser, session, '''!g_container_request && g_active_tab == 'pantry' &&
      Boolean(document.getElementById('container-pairing-banner')) &&
      Boolean(document.querySelector('[data-a="container-pick"][data-key="rice1"]'))''')
    assert evaluate(browser, session, '''(function pickTestItem()
    {
      document.querySelector('[data-a="container-pick"][data-key="rice1"]').click();
      if (g_active_tab != 'inventory' || document.activeElement.id != 'container-note') return false;
      if (!document.getElementById('container-pairing').textContent.includes('New tag for Rice')) return false;
      return !g_nfc_scan;
    })()''')
    settleScale(0.0, 300.0)
    evaluate(browser, session, '''(function pairInventoryTag()
    {
      let note = document.getElementById('container-note');
      note.value = 'Shelf <bin>';
      note.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('[data-a="container-pair"]').click();
    })()''')
    waitFor(browser, session, '''!g_container_request && !g_container_pairing &&
      document.getElementById('container-inventory').innerText.includes('Rice (Shelf <bin>)\\n300.0 g with container @') &&
      document.getElementById('container-inventory').textContent.includes('Tag paired.')''')
    names = {tag: container['name'] for tag, container in containers.readContainers().items()}
    assert names == {'04:aa:10': 'Oats', '04:bb:20': 'Rice'}, names
    kinds = [row['kind'] for row in containers.readLedger()]
    assert kinds == ['pair', 'reading', 'reading', 'reading', 'void', 'reading', 'update', 'pair', 'reading'], kinds

    # A paired tag scanned while another item's edit panel is open jumps to its own item.
    settleScale(0.0, 300.0)
    evaluate(browser, session, '''g_active_tab = 'pantry'; render();
      document.querySelector('[data-a="scoop-edit-open"][data-key="oats1"]').click();''')
    waitFor(browser, session, 'containerPairItem() == "oats1"')
    evaluate(browser, session, 'g_container_last_tag = ""; tapTestTag("04:bb:20")')
    waitFor(browser, session, '''!g_container_request && !g_edit_draft && g_scale_item_key == "rice1" &&
      containerWeighItem() == "rice1" && g_container_tap?.tag == "04:bb:20"''')
    # Scanning the open item's own tag with its panel scrolled away brings the panel back.
    evaluate(browser, session, 'window.scrollTo({top:0, behavior:"instant"}); g_container_last_tag = ""; tapTestTag("04:bb:20")')
    waitFor(browser, session, '!g_container_request')
    assert evaluate(browser, session, '''(function panelInView()
    {
      let top = document.getElementById('container-weigh-controls').closest('.scalepanel').getBoundingClientRect().top;
      return window.scrollY > 0 && top >= 0 && top < window.innerHeight;
    })()''')
    evaluate(browser, session, 'closeScaleEdit()')

    # Inventory can start without Web NFC, and a tag can stop that same session.
    evaluate(browser, session, '''window.test_nfc_reader = window.NDEFReader;
      window.NDEFReader = null;
      document.querySelector('[data-a="tab-open"][data-tab="inventory"]').click()''')
    waitFor(browser, session, '''!document.querySelector('[data-a="desk-water-nfc"]') &&
      document.querySelector('[data-a="desk-bottle-session"][data-command="start"]:enabled')''')
    bottle_dropdown = evaluate(browser, session, '''(function checkBottleDropdown()
    {
      let bottle = document.querySelector('.desk-water-bottle');
      let details = bottle.querySelector('details');
      let tag = details.querySelector('.desk-water-tag');
      let collapsed = !details.open && !bottle.innerText.includes('NFC tag') && !bottle.innerText.includes('Save');
      details.querySelector('summary').click();
      return {collapsed, open:details.open, tag:tag.innerText,
        empty:details.querySelector('[data-bottle-empty]').value,
        full:details.querySelector('[data-bottle-full-g]').value,
        volume:details.querySelector('[data-bottle-full]').value};
    })()''')
    assert bottle_dropdown == {'collapsed': True, 'open': True, 'tag': 'NFC tag 13:c7:9a:1f',
                               'empty': '300', 'full': '900', 'volume': '600'}, bottle_dropdown
    for width in (320, 390):
        cdp(browser, 'Emulation.setDeviceMetricsOverride',
            {'width': width, 'height': 844, 'deviceScaleFactor': 3, 'mobile': True}, session)
        layout = evaluate(browser, session, '''(function checkMobileBottleFields()
        {
          let root = document.documentElement;
          let scale = root.style.getPropertyValue('--mobile-font-size-ratio');
          root.style.setProperty('--mobile-font-size-ratio', '1.3');
          let bottle = document.querySelector('.desk-water-bottle');
          let fields = bottle.querySelector('.desk-water-bottle-fields');
          let start = bottle.querySelector('[data-a="desk-bottle-session"]').getBoundingClientRect();
          let save = bottle.querySelector('[data-a="desk-bottle-save"]').getBoundingClientRect();
          let name = fields.children[0].getBoundingClientRect();
          let empty = fields.children[1].getBoundingClientRect();
          let below_name = empty.top > name.bottom;
          let values_fit = true;
          let context = document.createElement('canvas').getContext('2d');
          for (let index = 1; index <= 3; ++index)
          {
            let input = fields.children[index].querySelector('input');
            let style = getComputedStyle(input);
            context.font = style.fontSize + ' ' + style.fontFamily;
            let width = input.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
            if (width + 1 < context.measureText('1075.5').width) values_fit = false;
            if (input.getBoundingClientRect().bottom != empty.bottom) below_name = false;
          }
          let fits_width = fields.scrollWidth == fields.clientWidth;
          if (scale) root.style.setProperty('--mobile-font-size-ratio', scale);
          else root.style.removeProperty('--mobile-font-size-ratio');
          return {below_name, values_fit, fits_width, save_at_right:save.right == start.right,
            save_on_row:save.bottom == empty.bottom, compact_save:save.width < 90};
        })()''')
        assert layout and all(layout.values()), (width, layout)
    cdp(browser, 'Emulation.clearDeviceMetricsOverride', {}, session)
    assert evaluate(browser, session, '''
      getComputedStyle(document.querySelector('[data-a="desk-bottle-session"]')).getPropertyValue('--session-color').trim() ==
      getComputedStyle(document.documentElement).getPropertyValue('--green').trim()''')
    scale['connected'] = False
    evaluate(browser, session, '''document.querySelector('[data-a="desk-bottle-session"]').click()''')
    waitFor(browser, session, '''document.querySelector('[data-command="check"]:enabled')''')
    settleScale(450.0)
    evaluate(browser, session, '''document.querySelector('[data-command="check"]').click()''')
    waitFor(browser, session, '''document.querySelector('[data-command="anchor"]:enabled')''')
    evaluate(browser, session, '''document.querySelector('[data-command="anchor"]').click()''')
    waitFor(browser, session, '''document.querySelector('[data-a="desk-bottle-session"][data-command="stop"]:enabled') &&
      document.getElementById('desk-water-controls').textContent.includes('Desk bottle recording')''')
    assert evaluate(browser, session, r'''(function checkBottleReading()
    {
      let details = document.querySelector('.desk-water-bottle details');
      if (!details.open) return false;
      let summary = details.querySelector('summary');
      summary.click();
      return !details.open && /150 mL in it @\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(summary.innerText);
    })()''')
    assert evaluate(browser, session, '''getComputedStyle(document.querySelector('[data-a="desk-bottle-session"]'))
      .getPropertyValue('--session-color').trim() == getComputedStyle(document.documentElement).getPropertyValue('--red').trim()''')
    assert water.readSession()['tag'] == '13:c7:9a:1f'
    evaluate(browser, session, '''window.NDEFReader = window.test_nfc_reader; startNfcScan('desk')''')
    waitFor(browser, session, 'g_nfc_scan.mode == "desk" && !g_desk_water_request')
    desk_water.last_tap['at'] = -desk_water.TAP_INTERVAL
    evaluate(browser, session, 'g_desk_water_last_tag = ""; tapTestTag("13:c7:9a:1f")')
    waitFor(browser, session, '''document.querySelector('[data-a="desk-bottle-session"][data-command="start"]:enabled')''')
    assert water.readSession() is None

    # A tap on another device updates the button without replacing the bottle settings fields.
    evaluate(browser, session, '''document.querySelector('[data-bottle-name]').value = 'Unsaved bottle name' ''')
    settleScale(450.0)
    desk_water.last_tap['at'] = -desk_water.TAP_INTERVAL
    code, reply = desk_water.applyWaterControl({'action': 'tap', 'tag': '13:c7:9a:1f'}, readScale)
    assert code == 200 and reply['recording']
    evaluate(browser, session, 'refreshDeskWaterIndicator()')
    waitFor(browser, session, '''document.querySelector('[data-a="desk-bottle-session"][data-command="stop"]:enabled')''')
    assert evaluate(browser, session, '''document.querySelector('[data-bottle-name]').value == 'Unsaved bottle name' ''')
    assert evaluate(browser, session, '''!document.getElementById('desk-water-controls').textContent.includes('Desk water ended.')''')
    evaluate(browser, session, '''document.querySelector('[data-a="desk-bottle-session"]').click()''')
    waitFor(browser, session, '''document.querySelector('[data-a="desk-bottle-session"][data-command="start"]:enabled')''')
    assert water.readSession() is None
    evaluate(browser, session, 'stopNfcScan(""); saveLocalText(DESK_WATER_NFC_KEY, null)')

    # The Hydration tab's desk flask fills to the latest desk-water weight minus the empty flask.
    assert evaluate(browser, session, '''(() => {
      g_active_tab = 'mass';
      g_view_date = todayISO();
      g_desk_water_recording = true;
      setDeskFlaskWeight(735, 335, 740);
      render();
      let cell = document.getElementById('desk-flask-cell');
      let waterCells = function waterCells(cell)
      {
        let total = 0;
        for (let pixel of cell.querySelectorAll('.desk-flask-water')) total += Number(pixel.getAttribute('width'));
        return total;
      };
      let part = waterCells(cell);
      let shown = !cell.hidden && cell.querySelector('.lab').textContent == '400 mL' &&
        !cell.querySelector('#desk-flask-hatch') &&
        getComputedStyle(cell.querySelector('.desk-flask-outline')).fill == getComputedStyle(cell.querySelector('.desk-flask-water')).fill;
      // A full flask fills every row below the neck's straight sides; 400 of 740 mL fills that share of the pixels.
      setDeskFlaskWeight(1075, 335, 740);
      render();
      cell = document.getElementById('desk-flask-cell');
      let full = waterCells(cell);
      let top = Math.min(...[...cell.querySelectorAll('.desk-flask-water')].map(pixel => Number(pixel.getAttribute('y'))));
      shown = shown && top == 12 && Math.abs(part/full - 400/740) < 0.03;
      setDeskFlaskWeight(735, 335, 740);
      g_desk_water_recording = false;
      updateDeskFlask();
      cell = document.getElementById('desk-flask-cell');
      let hatch = cell.querySelector('#desk-flask-hatch rect');
      let disconnected = hatch && waterCells(cell) == part &&
        getComputedStyle(cell.querySelector('.desk-flask-water')).fill.includes('#desk-flask-hatch') &&
        getComputedStyle(cell.querySelector('.desk-flask-outline')).fill == getComputedStyle(hatch).fill;
      // Off the LAN the saved weight still draws the flask, marked with when it was confirmed.
      g_desk_water_latest_g = null;
      loadDeskFlask();
      updateDeskFlask();
      cell = document.getElementById('desk-flask-cell');
      let saved = !cell.hidden && g_desk_water_latest_g == 735 &&
        /^400 mL@[0-9][0-9]:[0-9][0-9]$/.test(cell.querySelector('.lab').textContent);
      g_desk_water_latest_g = null;
      updateDeskFlask();
      return shown && disconnected && saved && document.getElementById('desk-flask-cell').hidden;
    })()''')
    # The bottle's full weight and full amount stay in step: grams = empty grams + mL.
    assert evaluate(browser, session, '''(() => {
      let box = document.createElement('div');
      box.innerHTML = `<input data-bottle-empty="t1" value="69"><input data-bottle-full-g="t1" value="">` +
        `<input data-bottle-full="t1" value="">`;
      document.body.append(box);
      let type = function type(field, value)
      {
        let input = box.querySelector('[data-bottle-' + field + ']');
        input.value = value;
        input.dispatchEvent(new Event('input', {bubbles:true}));
      };
      let volume = box.querySelector('[data-bottle-full]');
      let mass = box.querySelector('[data-bottle-full-g]');
      type('full-g', '807.5');
      let from_mass = volume.value == '738.5';
      type('full', '740');
      let from_volume = mass.value == '809';
      type('empty', '70');
      let from_empty = mass.value == '810' && volume.value == '740';
      box.remove();
      return from_mass && from_volume && from_empty && bottleFullGramsText(69, 738.5) == '807.5';
    })()''')
    assert evaluate(browser, session, '''(function checkTabScroll()
    {
      function openTab(tab)
      {
        document.querySelector('[data-a="tab-open"][data-tab="' + tab + '"]').click();
      }

      function tabOffset()
      {
        return -document.getElementById('tab-top').getBoundingClientRect().top;
      }

      document.getElementById('app').style.minHeight = 'calc(100vh + 1000px)';
      g_tab_scroll_offsets = {};
      openTab('mass');
      window.scrollBy({top:120, behavior:'instant'});
      openTab('pantry');
      if (Math.abs(tabOffset()) > 1) return false;
      window.scrollBy({top:260, behavior:'instant'});
      openTab('mass');
      if (Math.abs(tabOffset() - 120) > 1) return false;
      openTab('pantry');
      if (Math.abs(tabOffset() - 260) > 1) return false;
      openTab('pantry');
      return Math.abs(tabOffset()) <= 1;
    })()''')
    waitFor(browser, session, '!g_load_in_flight && !g_sync_in_flight')
    cdp(browser, 'Emulation.setTouchEmulationEnabled', {'enabled':True}, session)
    point = evaluate(browser, session, '''(function locateQuickLogShortcut()
    {
      addScoop('oats1');
      render();
      let button = document.querySelector('.quick-log-food[data-key="oats1"]');
      scrollBelowTabs(button);
      let bounds = button.getBoundingClientRect();
      return {x:bounds.left + bounds.width/2, y:bounds.top + bounds.height/2};
    })()''')
    assert point
    cdp(browser, 'Input.dispatchTouchEvent', {'type':'touchStart', 'touchPoints':[point]}, session)
    time.sleep(0.65)
    cdp(browser, 'Input.dispatchTouchEvent', {'type':'touchEnd', 'touchPoints':[]}, session)
    waitFor(browser, session, 'findScoopItem("oats1").quick_log_hidden && !g_sync_in_flight')
    assert evaluate(browser, session, '''(function restoreQuickLogShortcut()
    {
      if (document.querySelector('.quick-log-food[data-key="oats1"]') || g_scale_draft || logCount(g_view_date, 'oats1') < 1) return false;
      let backup = parseBackupTSV(buildBackupTSV().text);
      if (!backup.ok) return false;
      let button = document.querySelector('[data-a="scoop-edit-open"][data-key="oats1"]');
      button.click();
      let toggle = document.querySelector('[data-quick-log-hidden="edit"]');
      if (!toggle.checked) return false;
      toggle.click();
      document.querySelector('[data-a="scoop-edit-save"]').click();
      mergeScoopItems(backup.payload.scoop_items);
      let quick = document.querySelector('.quick-log-food[data-key="oats1"]');
      if (findScoopItem('oats1').quick_log_hidden || !quick) return false;
      quick.click();
      return Boolean(document.getElementById('quick-log-editor-title'));
    })()''')
    print('PASS: container pairing and weighing, Inventory, desk flask, tab scroll, Quick Log hide and restore')


if __name__ == '__main__':
    main(sys.argv[1])
