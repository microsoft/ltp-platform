// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const handler = {};
const mocks = {
  'http-errors': (status) => ({ status }),
  'async-lock': class {},
  openpaidbsdk: class {},
  '@dbc/write-merger/config': {},
  '@dbc/common/framework': {},
};
vm.runInNewContext(
  fs.readFileSync(require.resolve('../write-merger/handler'), 'utf8'),
  { module: handler, require: (name) => mocks[name] },
);

function check(method, type, headers = {}) {
  const req = {
    method,
    is: (value) => type === value,
    get: (name) => headers[name],
  };
  return handler.exports.requireServiceWrite(req, {}, (err) => err && err.status);
}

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
