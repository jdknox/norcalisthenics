'use strict';

/*
> [!WARNING]
> AI-generated Code:
*/

let protein_storage_url = '/api/storage';
let protein_storage_timeout_ms = 30000;

function proteinStorageUrl(key)
{
  return protein_storage_url + '?key=' + encodeURIComponent(key);
}

function requestProteinStorage(key, method, body, revision, on_result, on_error)
{
  let request = new XMLHttpRequest();
  request.open(method, proteinStorageUrl(key));
  request.responseType = 'json';
  request.timeout = protein_storage_timeout_ms;
  if (body != null) request.setRequestHeader('Content-Type', 'application/json; charset=utf-8');
  if (revision) request.setRequestHeader('If-Match', revision);
  request.onload = receiveStorage;
  request.onerror = failStorage;
  request.ontimeout = failStorage;
  /* An interrupted request fires only "abort"; without this the caller would wait forever. */
  request.onabort = failStorage;
  request.send(body);

  function receiveStorage()
  {
    let status = request.status;
    let result = request.response;
    if (status < 200 || status >= 300)
    {
      on_error({status, result, message:'storage request failed: ' + status});
      return;
    }
    if (!result || typeof result != 'object')
    {
      on_error({status, message:'storage returned invalid JSON'});
      return;
    }
    on_result(result);
  }

  function failStorage(event)
  {
    let detail = ' network request failed';
    if (event.type == 'timeout') detail = ' timed out after ' + request.timeout/1000 + ' seconds';
    if (event.type == 'abort') detail = ' was interrupted';
    on_error({message:'storage ' + method + detail});
  }
}

function getProteinStorage(key, on_result, on_error)
{
  requestProteinStorage(key, 'GET', null, null, on_result, on_error);
}

function setProteinStorage(key, value, revision, on_result, on_error)
{
  requestProteinStorage(key, 'POST', value, revision, on_result, on_error);
}
