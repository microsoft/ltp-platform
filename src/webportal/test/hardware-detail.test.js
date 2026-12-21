// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(
  path.join(__dirname, '../src/app/cluster-view/hardware/hardware-detail.component.js'),
  'utf8',
);

function render(search) {
  let locals;
  vm.runInNewContext(source, {
    window: { location: { search } },
    document: {},
    require(name) {
      if (name === 'querystring') return require('node:querystring');
      if (name === './hardware-detail.component.ejs') {
        return data => { locals = data; };
      }
    },
    $: () => ({
      ready: fn => fn(),
      text: value => ({ html: () => value.replaceAll('&', '&amp;').replaceAll('<', '&lt;') }),
      html() {},
    }),
  });
  return locals;
}

test('hardware breadcrumb text and the Grafana node parameter use separate encodings', () => {
  const result = render('?instance=rack%26west%3A9100');
  assert.equal(result.hostname, 'rack&amp;west');
  assert.equal(result.nodeQuery, 'rack%26west%3A9100');
  assert.equal(render('?instance=node1&instance=node2'), undefined);
  assert.equal(render('?instance='), undefined);
});
