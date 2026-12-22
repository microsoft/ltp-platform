// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const crypto = require('node:crypto');

const token = crypto.randomBytes(32).toString('hex');
function authFor(value) {
  const mod = {};
  vm.compileFunction(
    fs.readFileSync(require.resolve('../common/write-merger-auth'), 'utf8'),
    ['module', 'require', 'process'],
  )(mod, require, { env: { WRITE_MERGER_TOKEN: value } });
  return mod.exports;
}

const handler = {};
const mocks = {
  'http-errors': (status) => ({ status }),
  'async-lock': class {},
  openpaidbsdk: class {},
  '@dbc/write-merger/config': {},
  '@dbc/common/framework': {},
  '@dbc/common/write-merger-auth': authFor(token),
};
vm.runInNewContext(
  fs.readFileSync(require.resolve('../write-merger/handler'), 'utf8'),
  { module: handler, require: (name) => mocks[name] },
);

function check(method, type, headers = {}) {
  const values = { Authorization: `Bearer ${token}`, ...headers };
  const req = {
    method,
    is: (value) => type === value,
    get: (name) => values[name],
  };
  return handler.exports.requireServiceWrite(req, {}, (err) => err && err.status);
}

test('every write requires the dedicated token, but ping is public', async () => {
  for (const invalid of [undefined, '', ' ', 'invalid']) {
    assert.throws(() => authFor(invalid), /Missing or invalid WRITE_MERGER_TOKEN/);
  }
  const wrong = crypto.randomBytes(32).toString('hex');
  for (const method of ['PUT', 'PATCH', 'POST']) {
    for (const Authorization of [undefined, '', token, `Basic ${token}`, `Bearer ${wrong}`]) {
      assert.equal(check(method, 'application/json', { Authorization }), 401);
    }
  }
  const res = { status(code) { this.code = code; return this; }, json() {} };
  await handler.exports.ping({}, res, assert.fail);
  assert.equal(res.code, 200);
});

test('event client sends the service credential only on the configured request', async () => {
  const mod = {};
  const calls = [];
  const fetch = async (url, options) => {
    calls.push({ url, options });
    if (calls.length === 3) throw new Error(token);
    return { ok: calls.length === 1, status: 401 };
  };
  vm.compileFunction(
    fs.readFileSync(require.resolve('../common/post-watch-event'), 'utf8'),
    ['module', 'require'],
  )(mod, (name) => name === 'node-fetch' ? fetch : mocks[name]);
  const cfg = { writeMergerUrl: 'http://127.0.0.1:9748', writeMergerConnectionTimeoutSecond: 5 };
  await mod.exports(cfg, 'ADDED', '{}');
  await assert.rejects(mod.exports(cfg, 'DELETED', '{}'), /HTTP 401/);
  await assert.rejects(mod.exports(cfg, 'ADDED', '{}'), /event request failed/);
  for (const { url, options } of calls) {
    assert.ok(url.startsWith(`${cfg.writeMergerUrl}/api/v1/watchEvents/`));
    assert.equal(options.headers.Authorization, `Bearer ${token}`);
    assert.equal(options.redirect, 'error');
    assert.equal(options.body, '{}');
  }
});

test('watch events require a loopback socket, not a forwarded address', () => {
  const event = (remoteAddress) =>
    handler.exports.requireLocalEvent(
      { socket: { remoteAddress }, headers: { 'x-forwarded-for': '127.0.0.1' } },
      {},
      (err) => err && err.status,
    );
  for (const ip of ['127.0.0.1', '::1', '::ffff:127.0.0.1']) {
    assert.equal(event(ip), undefined);
  }
  assert.equal(event('192.0.2.10'), 403);
  assert.equal(event(undefined), 403);
});

test('allows service JSON and merge patches while rejecting simple form writes', () => {
  for (const method of ['POST', 'PUT', 'PATCH']) {
    assert.equal(check(method, 'application/json'), undefined);
    for (const type of ['application/x-www-form-urlencoded', 'text/plain', 'multipart/form-data', undefined]) {
      assert.equal(check(method, type), 415);
    }
  }
  assert.equal(check('PATCH', 'application/merge-patch+json'), undefined);
  assert.equal(check('POST', 'application/merge-patch+json'), 415);
});

test('browser headers block writes but not health checks', () => {
  for (const headers of [{ Origin: 'null' }, { 'Sec-Fetch-Site': 'same-site' }]) {
    assert.equal(check('POST', 'application/json', headers), 403);
    assert.equal(check('GET', undefined, headers), undefined);
  }
});
