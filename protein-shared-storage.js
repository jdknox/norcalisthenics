'use strict';

/*
> [!WARNING]
> AI-generated Code:
*/

let protein_storage_url = '/api/storage';
let protein_storage_timeout_ms = 10000;
let protein_storage_write_timeout_ms = 30000;

function proteinStorageUrl(key)
{
  return protein_storage_url + '?key=' + encodeURIComponent(key);
}

function readProteinStorageJson(response)
{
  return response.json().then(function(result)
  {
    if (!response.ok)
    {
      let error = new Error('storage request failed: ' + response.status);
      error.status = response.status;
      error.result = result;
      throw error;
    }

    return result;
  });
}

function proteinStorageFetch(url, options)
{
  // Saves upload the complete database, so allow extra time on slow links.
  let timeout_ms = options.method == 'POST' ? protein_storage_write_timeout_ms : protein_storage_timeout_ms;
  let controller = new AbortController();
  let timed_out = false;
  let timeout_id = setTimeout(function()
  {
    timed_out = true;
    controller.abort();
  }, timeout_ms);

  options.signal = controller.signal;

  return fetch(url, options).then(function(response)
  {
    clearTimeout(timeout_id);
    return response;
  }, function(error)
  {
    clearTimeout(timeout_id);
    if (timed_out) throw new Error('storage ' + options.method + ' timed out after ' + timeout_ms/1000 + ' seconds');
    throw error;
  });
}

function getProteinStorage(key)
{
  return proteinStorageFetch(proteinStorageUrl(key), {
    method: 'GET',
    cache: 'no-store'
  }).then(readProteinStorageJson);
}

function setProteinStorage(key, value, revision)
{
  let headers = {
    'Content-Type': 'application/json; charset=utf-8'
  };

  if (revision) headers['If-Match'] = revision;

  return proteinStorageFetch(proteinStorageUrl(key), {
    method: 'POST',
    headers: headers,
    body: value
  }).then(readProteinStorageJson);
}

window.storage = {
  get: getProteinStorage,
  set: setProteinStorage
};
