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
    print('PASS: logged recipe names open and close their ingredients')


if __name__ == '__main__':
    main(sys.argv[1])
