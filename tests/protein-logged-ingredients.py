"""Run from the repo root with python3 tests/protein-logged-ingredients.py /path/to/chrome."""

import atexit
import datetime
import json
import runpy
import subprocess
import sys
import tempfile


def main(chrome):
    harness = runpy.run_path('tests/protein-offline-cache.py')
    evaluate = harness['evaluate']
    waitFor = harness['waitFor']
    fixture = tempfile.TemporaryDirectory(prefix='protein-logged-ingredients-test-')
    atexit.register(fixture.cleanup)
    today = datetime.date.today().isoformat()
    payload = {
        'foods': [],
        'scoop_items': [
            {'key': 'food', 'name': 'Food', 'scoop_g': 40, 'protein_g': 8, 'kcal': 90},
            {'key': 'recipe', 'name': 'Stew', 'yield_g': 200, 'ingredients': [{'item_key': 'food', 'grams': 80}]}
        ],
        'log': {today: [
            {'id': 'plain', 'item_key': 'food', 'grams': 40, 'protein_g': 8, 'kcal': 90},
            {'id': 'stew', 'item_key': 'recipe', 'grams': 100, 'protein_g': 3, 'kcal': 36,
             'recipe_snapshot': {'name': 'Stew', 'ingredients': [{'item_key': 'food', 'name': 'Food', 'grams': 80}]}}
        ]}
    }
    handle = open(fixture.name + '/storage.json', 'w')
    json.dump({'protein-loadout:v1': payload}, handle)
    handle.close()
    server, port = harness['startServer'](0, fixture.name)
    browser = subprocess.Popen([
        'sh', '-c', 'exec "$@" 3<&0 4>&1', 'chrome-pipe', chrome, '--headless=new', '--disable-gpu',
        '--no-sandbox', '--remote-debugging-pipe', '--user-data-dir=' + fixture.name + '/chrome', 'about:blank'
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    atexit.register(harness['stopProcess'], browser)
    target = harness['cdp'](browser, 'Target.createTarget', {'url':'about:blank'})['result']['targetId']
    session = harness['cdp'](browser, 'Target.attachToTarget', {'targetId':target, 'flatten':True})['result']['sessionId']
    harness['cdp'](browser, 'Page.navigate', {'url':f'http://127.0.0.1:{port}/protein-loadout.html'}, session)
    waitFor(browser, session, '!g_load_in_flight && Boolean(document.querySelector(".logged-food-item"))')

    # A recipe's name carries the arrow in front and opens its ingredients; plain items stay plain text.
    toggle = '[data-a="logged-ingredients-toggle"][data-entry="stew"]'
    assert evaluate(browser, session, f'''(() => {{
      let toggle = document.querySelector('{toggle}');
      return toggle.textContent.trim() == '▸Stew' && toggle.getAttribute('aria-expanded') == 'false' &&
        document.querySelectorAll('[data-a="logged-ingredients-toggle"]').length == 1 &&
        !document.querySelector('.logged-recipe-ingredients [data-a="recipe-from-log"]');
    }})()''')
    evaluate(browser, session, f'document.querySelector(\'{toggle}\').click()')
    assert evaluate(browser, session, f'''(() => {{
      let toggle = document.querySelector('{toggle}');
      let list = document.querySelector('.logged-recipe-ingredients');
      return toggle.textContent.trim() == '▾Stew' && toggle.getAttribute('aria-expanded') == 'true' &&
        list.textContent.includes('Food') && Boolean(list.querySelector('[data-a="recipe-from-log"]'));
    }})()''')
    evaluate(browser, session, f'document.querySelector(\'{toggle}\').click()')
    assert evaluate(browser, session, f'''document.querySelector('{toggle}').textContent.trim() == '▸Stew' &&
      !document.querySelector('.logged-recipe-ingredients [data-a="recipe-from-log"]')''')

    # On a phone the pantry search ends the pinned header; typing in it hides the tabs and dates, other fields hide only the dates.
    harness['cdp'](browser, 'Emulation.setFocusEmulationEnabled', {'enabled': True}, session)
    harness['cdp'](browser, 'Emulation.setDeviceMetricsOverride', {'width': 400, 'height': 800, 'deviceScaleFactor': 1, 'mobile': True}, session)
    assert evaluate(browser, session, '''(() => {
      let navigation = document.querySelector('.app-navigation');
      let tabs = navigation.querySelector('.apptabs');
      return navigation.lastElementChild.classList.contains('scoopsearch') &&
        tabs.innerText.split(/\\s+/).join(' ').trim() == 'pantry hydro trends inv. ⌖ ↓' && getComputedStyle(tabs).display != 'none';
    })()''')
    visible = 'getComputedStyle(document.querySelector(".app-navigation ' + '%s' + '")).display != "none"'
    evaluate(browser, session, 'document.getElementById("scoop-search").focus(); true')
    waitFor(browser, session, f'document.body.classList.contains("typing") && !({visible % ".apptabs"}) && !({visible % ".dateblock"})')
    evaluate(browser, session, 'document.getElementById("scoop-search").blur(); document.querySelector(".logged-food-note-input").focus(); true')
    waitFor(browser, session, f'document.body.classList.contains("typing") && {visible % ".apptabs"} && !({visible % ".dateblock"})')
    evaluate(browser, session, 'document.querySelector(".logged-food-note-input").blur(); true')
    # The header comes back once the event that moved focus is done.
    waitFor(browser, session, '''!document.body.classList.contains('typing') &&
      getComputedStyle(document.querySelector('.app-navigation .apptabs')).display != 'none' &&
      getComputedStyle(document.querySelector('.app-navigation .dateblock')).display != 'none' ''')
    # Closing the keyboard with focus kept (Android's back gesture) brings the date controls back.
    metrics = {'width': 400, 'deviceScaleFactor': 1, 'mobile': True}
    evaluate(browser, session, 'document.querySelector(".logged-food-note-input").focus()')
    harness['cdp'](browser, 'Emulation.setDeviceMetricsOverride', dict(metrics, height=400), session)
    waitFor(browser, session, 'g_typing_window_height == 400 && document.body.classList.contains("typing")')
    harness['cdp'](browser, 'Emulation.setDeviceMetricsOverride', dict(metrics, height=800), session)
    waitFor(browser, session, 'window.innerHeight == 800 && !document.body.classList.contains("typing")')
    evaluate(browser, session, '''document.activeElement.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true}));
      document.activeElement.dispatchEvent(new PointerEvent('pointerup', {bubbles:true})); true''')
    waitFor(browser, session, 'document.body.classList.contains("typing")')
    evaluate(browser, session, 'document.activeElement.blur()')
    waitFor(browser, session, '!document.body.classList.contains("typing")')

    # Header changes keep the page still: leaving a field restores the dates without moving it,
    # unless the header would cover it, and the browser's focus scrolling stops below the header.
    assert evaluate(browser, session, '''(() => {
      window.scrollTo(0, 700);
      // A plain field: the note inputs save and redraw on blur, which would replace them.
      let field = document.createElement('input');
      document.querySelector('.pantrytable').before(field);
      window.scrollTo(0, window.scrollY + field.getBoundingClientRect().top - 400);
      field.focus();
      let before = field.getBoundingClientRect().top;
      let typing_kept = Math.abs(field.getBoundingClientRect().top - before) < 1;
      field.id = 'steady-field';
      window.g_steady_before = before;
      let padding = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop);
      field.blur();
      return typing_kept && padding >= document.querySelector('.app-navigation').offsetHeight;
    })()''')
    waitFor(browser, session, '!document.body.classList.contains("typing")')
    assert evaluate(browser, session, '''(() => {
      let field = document.getElementById('steady-field');
      let navigation_bottom = document.querySelector('.app-navigation').getBoundingClientRect().bottom;
      let after = field.getBoundingClientRect().top;
      field.remove();
      return after >= navigation_bottom && (Math.abs(after - g_steady_before) < 1 || after - navigation_bottom < 10);
    })()''')

    # Typing moves the pantry list under the search; ⌫ clears and keeps focus, ✕ clears and blurs.
    assert evaluate(browser, session, '''(() => {
      let search = document.getElementById('scoop-search');
      search.focus();
      search.value = 'stew';
      search.dispatchEvent(new Event('input', {bubbles:true}));
      return true;
    })()''')
    waitFor(browser, session, 'window.scrollY > 0')
    assert evaluate(browser, session, '''(() => {
      let search = document.getElementById('scoop-search');
      let navigation = document.querySelector('.app-navigation').getBoundingClientRect();
      // The first matching group's row, else the item list (not the Custom row's table above quick log).
      let target = document.querySelector('#pantry-items .groupheader.searchmatch') || document.getElementById('pantry-items').closest('table');
      let list_top = target.getBoundingClientRect().top;
      let jumped = window.scrollY > 0 && Math.abs(list_top - navigation.bottom - 8) < 2;
      // Android reveals the focused search whenever the keyboard opens; that must not scroll the page.
      let scrolled = window.scrollY;
      search.scrollIntoView({block:'nearest'});
      jumped = jumped && window.scrollY == scrolled;
      document.querySelector('[data-a="scoop-search-clear"]').click();
      let cleared = search.value == '' && document.activeElement == search;
      search.value = 'food';
      search.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('[data-a="scoop-search-close"]').click();
      let closed = search.value == '' && document.activeElement != search && g_scoop_search_raw == '' &&
        document.querySelector('[data-a="scoop-search-close"]').disabled;
      return jumped && cleared && closed;
    })()''')
    # An open group's name row pins at the bottom of the pinned header while its items scroll by.
    assert evaluate(browser, session, '''(() => {
      g_scoop_items.forEach(item => item.tags = ['drinks']);
      g_collapsed_groups = {};
      render();
      let row = document.querySelector('.groupheader td');
      window.scrollTo(0, window.scrollY + row.getBoundingClientRect().top + 30);
      let pinned = Math.abs(row.getBoundingClientRect().top - document.querySelector('.app-navigation').getBoundingClientRect().bottom) < 1;
      window.scrollTo(0, 0);
      return pinned;
    })()''')
    # Searching jumps to the first group with a match, even when another group's row is pinned.
    evaluate(browser, session, '''(() => {
      g_scoop_items.forEach((item, i) => item.tags = [item.name == 'Food' || i % 2 ? 'zz-food' : 'aa-stew']);
      render();
      window.scrollTo(0, document.body.scrollHeight);
      let search = document.getElementById('scoop-search');
      search.focus();
      search.value = 'food';
      search.dispatchEvent(new Event('input', {bubbles:true}));
      return true;
    })()''')
    waitFor(browser, session, '''(() => {
      let row = document.querySelector('#pantry-items .groupheader.searchmatch');
      return row && row.textContent.includes('zz-food') &&
        Math.abs(row.getBoundingClientRect().top - document.querySelector('.app-navigation').getBoundingClientRect().bottom - 8) < 2;
    })()''')

    # A touchscreen tap: the finger lifts, then focus leaves the search, then the click comes.
    assert evaluate(browser, session, '''(() => {
      let toggle = document.querySelector('#pantry-items .groupheader.searchmatch [data-a="group-toggle"]');
      let top = toggle.getBoundingClientRect().top;
      toggle.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true}));
      toggle.dispatchEvent(new PointerEvent('pointerup', {bubbles:true}));
      document.getElementById('scoop-search').blur();
      let still = document.body.classList.contains('typing-search') && toggle.getBoundingClientRect().top == top;
      document.getElementById('scoop-search').focus();
      return still;
    })()''')
    waitFor(browser, session, 'document.body.classList.contains("typing-search")')

    # Tapping the matched group: the header waits for the tap to finish, the click reaches the
    # group, and the group row ends up right under the restored header, not hidden by it.
    assert evaluate(browser, session, '''(() => {
      let row = document.querySelector('#pantry-items .groupheader.searchmatch');
      let toggle = row.querySelector('[data-a="group-toggle"]');
      let key = toggle.dataset.group;
      toggle.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true}));
      document.getElementById('scoop-search').blur();
      let held = document.body.classList.contains('typing-search');
      toggle.dispatchEvent(new PointerEvent('pointerup', {bubbles:true}));
      toggle.click();
      window.g_tap_result = {held, collapsed: !!g_collapsed_groups[key], key};
      return held;
    })()''')
    waitFor(browser, session, '''(() => {
      let row = document.querySelector('#pantry-items .groupheader[data-pantry-group="' + g_tap_result.key + '"]');
      let navigation = document.querySelector('.app-navigation').getBoundingClientRect();
      return !document.body.classList.contains('typing') && g_tap_result.collapsed &&
        row.getBoundingClientRect().top >= navigation.bottom - 1;
    })()''')
    evaluate(browser, session, 'g_collapsed_groups = {}; document.querySelector(\'[data-a="scoop-search-close"]\').click(); true')
    # Real touch input: tap the search, type, then tap the matched group. Focus moving must not
    # shift the page before the click, or the click lands on whatever slid under the finger.
    harness['cdp'](browser, 'Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1}, session)
    evaluate(browser, session, '''(() => {
      g_scoop_items.forEach((item, i) => item.tags = [item.name == 'Food' || i % 2 ? 'zz-food' : 'aa-stew']);
      g_collapsed_groups = {};
      render();
      window.scrollTo(0, 0);
      window.g_clicks = [];
      document.addEventListener('click', ev => g_clicks.push(ev.target.closest('[data-a]')?.dataset.a || ev.target.id), true);
      return true;
    })()''')

    def touch(selector):
        box = json.loads(evaluate(browser, session, f'JSON.stringify(document.querySelector({json.dumps(selector)}).getBoundingClientRect())'))
        point = {'x': box['x'] + box['width']/2, 'y': box['y'] + box['height']/2}
        harness['cdp'](browser, 'Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]}, session)
        harness['cdp'](browser, 'Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []}, session)

    touch('#scoop-search')
    waitFor(browser, session, 'g_clicks.join() == "scoop-search" && document.body.classList.contains("typing-search")')
    harness['cdp'](browser, 'Input.insertText', {'text': 'food'}, session)
    waitFor(browser, session, '''Math.abs(document.querySelector('#pantry-items .groupheader.searchmatch').getBoundingClientRect().top -
      document.querySelector('.app-navigation').getBoundingClientRect().bottom - 8) < 2''')
    touch('#pantry-items .groupheader.searchmatch [data-a="group-toggle"]')
    waitFor(browser, session, '''g_clicks.join() == "scoop-search,group-toggle" && g_collapsed_groups['zz-food'] &&
      !document.body.classList.contains('typing') &&
      document.querySelector('[data-pantry-group="zz-food"]').getBoundingClientRect().top >=
      document.querySelector('.app-navigation').getBoundingClientRect().bottom - 1''')
    harness['cdp'](browser, 'Emulation.setTouchEmulationEnabled', {'enabled': False}, session)
    print('PASS: logged recipe names open and close their ingredients, phone header, typing mode and pantry search')


if __name__ == '__main__':
    main(sys.argv[1])
