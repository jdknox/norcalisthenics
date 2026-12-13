"""Run from the repo root with python3 tests/protein-pantry-nutrition.py."""

import atexit
import csv
import http.client
import io
import json
import runpy
import tempfile


PATH = '/api/protein-pantry-nutrition.csv'
HEADER = ['date', 'entry_id', 'item_key', 'name', 'grams', 'protein_g', 'kcal',
          'sodium_mg', 'carbohydrate_g', 'fat_g', 'estimate_basis']


def main():
    harness = runpy.run_path('tests/protein-offline-cache.py')
    fixture = tempfile.TemporaryDirectory(prefix='protein-nutrition-test-')
    atexit.register(fixture.cleanup)
    server, port = harness['startServer'](0, fixture.name)
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    connection.request('GET', PATH)
    response = connection.getresponse()
    assert response.status == 200
    assert list(csv.reader(io.StringIO(response.read().decode()))) == [HEADER]

    payload = {
        'scoop_items': [
            {'key': 'food', 'name': 'Food, plain', 'scoop_g': 40, 'protein_g': 8, 'kcal': 90,
             'sodium_mg_100g': 125, 'carbohydrate_100g': 0, 'fat_100g': 6.25},
            {'key': 'unknown', 'name': 'Unknown', 'sodium_mg_100g': 200, 'fat_100g': 4},
            {'key': 'recipe', 'name': 'Recipe', 'yield_g': 200,
             'ingredients': [{'item_key': 'food', 'grams': 80}]},
            {'key': 'nested', 'name': 'Nested', 'yield_g': 100,
             'ingredients': [{'item_key': 'recipe', 'grams': 100}]}
        ],
        'log': {
            '2026-01-01': [
                {'id': 'plain', 'item_key': 'food', 'grams': 40, 'protein_g': 7, 'kcal': 88},
                {'id': 'deleted', 'item_key': 'food', 'grams': 40, 'delete_count': 1},
                {'id': 'legacy-deleted', 'item_key': 'food', 'grams': 40},
                {'id': 'snapshot', 'item_key': 'custom', 'grams': 80, 'protein_g': 9,
                 'recipe_snapshot': {'name': 'Meal', 'ingredients': [
                     {'item_key': 'food', 'grams': 60}, {'item_key': 'unknown', 'grams': 20}]}},
                {'id': 'current', 'item_key': 'nested', 'grams': 50, 'protein_g': 4},
                {'id': 'custom', 'item_key': 'custom', 'note': 'Other', 'protein_g': 5}
            ],
            '2026-01-02': {'food': 1}
        },
        'deleted_log_entry_ids': {'legacy-deleted': True}
    }
    storage_path = fixture.name + '/storage.json'
    handle = open(storage_path, 'w')
    json.dump({'protein-loadout:v1': json.dumps(payload)}, handle)
    handle.close()
    connection.request('GET', PATH)
    response = connection.getresponse()
    assert response.status == 200
    assert response.getheader('Content-Type') == 'text/plain; charset=utf-8'
    assert response.getheader('Content-Disposition') == None
    assert 'no-store' in response.getheader('Cache-Control')
    rows = list(csv.DictReader(io.StringIO(response.read().decode())))
    assert len(rows) == 5
    assert [(row['entry_id'], row['protein_g'], row['kcal'], row['sodium_mg'],
             row['carbohydrate_g'], row['fat_g'], row['estimate_basis']) for row in rows] == [
        ('plain', '7', '88', '50', '0', '2.5', 'pantry_item'),
        ('snapshot', '9', '', '115', '', '4.55', 'logged_ingredients'),
        ('current', '4', '', '25', '0', '1.25', 'current_recipe'),
        ('custom', '5', '', '', '', '', ''),
        ('', '8', '90', '50', '0', '2.5', 'pantry_item')
    ]
    assert rows[0]['name'] == 'Food, plain'
    connection.request('PUT', PATH, '{}')
    response = connection.getresponse()
    assert response.status == 404
    response.read()
    connection.close()
    handle = open(storage_path)
    assert json.load(handle)['protein-loadout:v1'] == json.dumps(payload)
    handle.close()
    harness['stopProcess'](server)
    print('PASS: read-only pantry nutrition CSV')


if __name__ == '__main__':
    main()
