// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

function load(file, dependencies) {
  const source = readFileSync(path.join(__dirname, '..', file), 'utf8');
  const context = {
    module: { exports: {} },
    require: (name) => dependencies[name] || {},
    process: { env: {} },
    setInterval() {},
  };
  vm.runInNewContext(source, context, { filename: file });
  return context.module.exports;
}

let delivery;
const mail = load('models/mail.js', {
  path: path.posix,
  '@alert-handler/common/logger': { info() {}, error() {} },
  ejs: {
    escapeXML: (value) => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'),
  },
  nodemailer: { createTransport() {} },
  'email-templates': class {
    send(options) { delivery = options; }
  },
});

test('the webhook listener binds only to the pod loopback interface', () => {
  let address;
  load('index.js', {
    express: () => ({ use() {}, listen(port, host) { address = host; } }),
    'body-parser': { json() {}, urlencoded() {} },
    'express-bearer-token': () => {},
  });
  assert.equal(address, '127.0.0.1');
});

test('only local JSON webhook requests without browser headers reach actions', () => {
  let guard;
  const router = {
    use(prefix, middleware) {
      assert.equal(prefix, '/alert-handler');
      guard = middleware;
    },
    route() { return { post() {} }; },
  };
  load('routes/actions.js', {
    express: { Router: () => router },
    '@alert-handler/models/mail': mail,
  });
  const check = (remoteAddress, headers = {}, json = true, query = {}) =>
    guard({
      socket: { remoteAddress }, get: (name) => headers[name], query,
      is: (type) => json && type === 'application/json',
    }, { sendStatus: (code) => code }, () => 200);
  for (const peer of ['127.0.0.1', '::1', '::ffff:127.0.0.1']) {
    assert.equal(check(peer), 200);
  }
  assert.equal(check('192.0.2.5', { 'X-Forwarded-For': '127.0.0.1' }), 403);
  assert.equal(check('::1', { Origin: 'null' }), 403);
  assert.equal(check('::1', { 'Sec-Fetch-Site': 'same-origin' }), 403);
  assert.equal(check('::1', {}, false), 415);
  assert.equal(check('::1', {}, true, { template: ['a', 'b'] }), 400);
});

test('mail resolves only a single template directory; Lucia keeps tables and inline PNGs', async () => {
  for (const name of ['.', '..', 'a/b', 'a\\b', ['a'], null]) {
    await assert.rejects(mail.sendEmail(name), /Invalid mail template/);
  }
  await mail.sendEmail('cluster-report-lucia', 'test@example.test', [], { body: {} });
  assert.equal(delivery.template, '/etc/alerthandler/templates/cluster-report-lucia');
  const { renderReport } = delivery.locals;
  const report = '<table><tr><td>A &amp; B</td></tr></table><img alt="plot" src="data:image/png;base64,YQ==" />';
  assert.equal(renderReport(report), report);
  assert.equal(renderReport('<custom>1 & 2</custom>'), '&lt;custom&gt;1 &amp; 2&lt;/custom&gt;');
  assert.equal(renderReport('<p class="note">'), '&lt;p class="note"&gt;');
});
