const assert = require('node:assert/strict');
const { test, afterEach } = require('node:test');
const path = require('node:path');
const Module = require('node:module');
const esbuild = require('../frontend/node_modules/esbuild');
const result = esbuild.buildSync({entryPoints: [path.resolve(__dirname, '../frontend/src/api/client.ts')], bundle: true, platform: 'node', format: 'cjs', write: false});
const compiled = new Module('api-client-test', module);
compiled._compile(result.outputFiles[0].text, 'api-client-test.cjs');
const { api, request, send, apiUrl, setCsrf, ApiError, clearReadCache } = compiled.exports;
const originalFetch = global.fetch;
afterEach(() => { global.fetch = originalFetch; setCsrf(''); clearReadCache(); });

test('one URL builder maps domains and preserves query and encoded IDs', () => {
  assert.equal(apiUrl('/projects/p/writing-sessions/s/resume', 'POST'), '/api/v2/projects/p/writing/sessions/s/actions/resume');
  assert.equal(apiUrl('/settings'), '/api/v2/model-profiles/primary');
  assert.equal(apiUrl('/projects/p/evidence-knowledge/units?query=a%26b'), '/api/v2/projects/p/knowledge/sources/units?query=a%26b');
  assert.equal(apiUrl('/files/f%20a/download'), '/api/v2/files/f%20a/download');
  assert.throws(() => apiUrl('https://evil.invalid'), /路径/);
});

test('collection envelope unwraps for existing pages, remains available through request', async () => {
  global.fetch = async () => Response.json({data: {items: [{id: 'p'}], next_cursor: null, total: 1}, meta: {api_version: 'v2', kind: 'collection', request_id: 'req-test'}});
  assert.deepEqual(await api('/projects'), [{id: 'p'}]);
  assert.equal((await request('/projects')).data.total, 1);
});

test('task response unwraps without losing links in the full contract', async () => {
  global.fetch = async () => Response.json({data: {task: {id: 't', status: 'queued'}, links: {self: '/api/v2/tasks/t'}}, meta: {api_version: 'v2', kind: 'task'}});
  assert.equal((await api('/tasks/t')).id, 't');
  assert.equal((await request('/tasks/t')).data.links.self, '/api/v2/tasks/t');
});

test('Headers instances, CSRF, request id and idempotency headers reach the server', async () => {
  setCsrf('csrf-fake');
  global.fetch = async (url, options) => {
    assert.equal(url, '/api/v2/projects/p/writing/sessions');
    assert.equal(options.headers.get('Idempotency-Key'), 'stable-key');
    assert.equal(options.headers.get('X-CSRF-Token'), 'csrf-fake');
    assert.ok(options.headers.get('X-Request-Id').startsWith('req_'));
    return Response.json({data: {}, meta: {api_version: 'v2'}});
  };
  await api('/projects/p/writing-sessions', {method: 'POST', body: '{}', headers: new Headers({'Idempotency-Key': 'stable-key'})});
});

test('multipart uploads preserve the browser boundary', async () => {
  global.fetch = async (_, options) => { assert.equal(options.headers.has('Content-Type'), false); return Response.json({ok: true}); };
  const form = new FormData(); form.append('file', new Blob(['raw']), 'source.txt');
  assert.deepEqual(await api('/projects/p/files', {method: 'POST', body: form}), {ok: true});
});

test('unknown upstream errors retain request id and never automatically retry', async () => {
  let calls = 0;
  global.fetch = async () => { calls++; return Response.json({data: null, error: {code: 'UPSTREAM_ERROR', message: 'unknown', unknown_outcome: true, retriable: false}, meta: {api_version: 'v2'}}, {status: 502, headers: {'X-Request-Id': 'trace-1'}}); };
  await assert.rejects(send('/projects/p/writing-sessions'), e => e instanceof ApiError && e.unknownOutcome && e.requestId === 'trace-1');
  assert.equal(calls, 1);
});

test('caller cancellation works when a timeout is also configured', async () => {
  global.fetch = async (_, options) => new Promise((resolve, reject) => {
    if (options.signal.aborted) reject(options.signal.reason);
    else options.signal.addEventListener('abort', () => reject(options.signal.reason));
  });
  const control = new AbortController();
  const pending = api('/projects', {signal: control.signal, timeout: 10000});
  control.abort();
  await assert.rejects(pending, {name: 'AbortError'});
});

test('simultaneous reads share transport and one subscriber can cancel independently', async () => {
  let calls = 0, complete, transportSignal;
  global.fetch = async (_, options) => {
    calls++; transportSignal = options.signal;
    return new Promise(resolve => { complete = () => resolve(Response.json({value: 7})); });
  };
  const controller = new AbortController();
  const cancelled = api('/shared-read', {signal: controller.signal});
  const kept = api('/shared-read');
  controller.abort();
  await assert.rejects(cancelled, {name: 'AbortError'});
  assert.equal(transportSignal.aborted, false);
  complete();
  assert.deepEqual(await kept, {value: 7});
  assert.equal(calls, 1);
});

test('last subscriber cancellation aborts transport and a later read starts fresh', async () => {
  let calls = 0, signal;
  global.fetch = async (_, options) => {
    calls++; signal = options.signal;
    if (calls > 1) return Response.json({fresh: true});
    return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
  };
  const controller = new AbortController();
  const pending = api('/cancel-all', {signal: controller.signal});
  controller.abort();
  await assert.rejects(pending, {name: 'AbortError'});
  assert.equal(signal.aborted, true);
  assert.deepEqual(await api('/cancel-all'), {fresh: true});
  assert.equal(calls, 2);
});

test('a mutation prevents subsequent reads from joining an older request', async () => {
  let reads = 0, complete;
  global.fetch = async (_, options) => {
    if (options.method === 'POST') return Response.json({saved: true});
    reads++;
    if (reads === 1) return new Promise(resolve => { complete = () => resolve(Response.json({value: 'old'})); });
    return Response.json({value: 'new'});
  };
  const old = api('/mutable-resource');
  await api('/mutable-resource', {method: 'POST', body: '{}'});
  assert.deepEqual(await api('/mutable-resource'), {value: 'new'});
  complete();
  assert.deepEqual(await old, {value: 'old'});
  assert.equal(reads, 2);
});

test('completed and failed reads are evicted instead of returning stale results', async () => {
  let calls = 0;
  global.fetch = async () => {
    calls++;
    return calls === 1 ? Response.json({detail: 'temporary'}, {status: 503}) : Response.json({calls});
  };
  await assert.rejects(api('/retry-read'), {status: 503});
  assert.deepEqual(await api('/retry-read'), {calls: 2});
  assert.deepEqual(await api('/retry-read'), {calls: 3});
});


test('opted-in browser reads reuse a bounded snapshot and return isolated values', async () => {
  let calls = 0;
  global.fetch = async () => Response.json({value: ++calls});
  const first = await api('/cached-page', {cacheTtl: 2000});
  first.value = 99;
  assert.deepEqual(await api('/cached-page', {cacheTtl: 2000}), {value: 1});
  assert.equal(calls, 1);
  assert.deepEqual(await api('/cached-page', {cache: 'reload'}), {value: 2});
  assert.deepEqual(await api('/cached-page', {cacheTtl: 2000}), {value: 3});
});

test('a mutation and a session change invalidate completed browser reads', async () => {
  let calls = 0;
  global.fetch = async () => Response.json({value: ++calls});
  await api('/cached-mutable', {cacheTtl: 2000});
  await api('/save', {method: 'POST', body: '{}'});
  assert.deepEqual(await api('/cached-mutable', {cacheTtl: 2000}), {value: 3});
  setCsrf('new-session');
  assert.deepEqual(await api('/cached-mutable', {cacheTtl: 2000}), {value: 4});
});

test('a read completed after mutation cannot refill browser cache', async () => {
  let reads = 0, complete;
  global.fetch = async (_, options) => {
    if (options.method === 'POST') return Response.json({saved: true});
    reads++;
    if (reads === 1) return new Promise(resolve => { complete = () => resolve(Response.json({value: 'old'})); });
    return Response.json({value: 'new'});
  };
  const old = api('/cached-race', {cacheTtl: 2000});
  await api('/save', {method: 'POST', body: '{}'});
  complete(); await old;
  assert.deepEqual(await api('/cached-race', {cacheTtl: 2000}), {value: 'new'});
  assert.equal(reads, 2);
});
