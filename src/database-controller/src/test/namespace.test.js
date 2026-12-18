// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function loadClient(namespace) {
  const requests = [];
  const informers = [];
  const api = new Proxy({}, {
    get: (_, method) => async (parameters) => {
      requests.push({ method, ...parameters });
      return {};
    },
  });
  const context = {
    module: { exports: {} },
    process: { env: { PAI_NAMESPACE: namespace } },
    require(name) {
      if (name === '@kubernetes/client-node') return {
        KubeConfig: class {
          loadFromClusterAndUser() {}
          makeApiClient() { return api; }
        },
        makeInformer: (_, url, list) => {
          const informer = { url, list };
          informers.push(informer);
          return informer;
        },
        setHeaderOptions: () => ({}),
        PatchStrategy: {},
      };
      if (name === './config') return {};
      if (name === './logger') return { info() {} };
      if (name === './util') return { timeoutDecorator: (fn) => fn };
      throw new Error(`Unexpected dependency ${name}`);
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../common/k8s.js'), 'utf8'), context);
  return { client: context.module.exports, requests, informers };
}

for (const namespace of ['', 'default', 'other']) {
  test(`framework clients ignore namespace env ${namespace || '(unset)'} and preserve explicit namespaces`, async () => {
    const { client, requests, informers } = loadClient(namespace);
    await client.getFramework('job');
    await client.listFramework();
    await client.createFramework({ metadata: {} });
    await client.patchFramework('job', {});
    await client.deleteFramework('job');
    await client.deleteSecret('credentials');
    client.getFrameworkInformer();
    client.getEventInformer();
    for (const informer of informers) {
      assert.ok(informer.url.includes('/namespaces/ltp/'));
      await informer.list();
    }
    assert.ok(requests.every((request) => request.namespace === 'ltp'));

    requests.length = 0;
    await client.getFramework('job', 'historical');
    await client.createFramework({ metadata: { namespace: 'historical' } });
    await client.patchFramework('job', { metadata: { namespace: 'historical' } });
    await client.deleteFramework('job', 'historical');
    await client.deleteSecret('credentials', 'historical');
    assert.ok(requests.every((request) => request.namespace === 'historical'));

    requests.length = 0;
    await client.getFramework('job', 'default');
    await client.createFramework({ metadata: { namespace: 'default' } });
    await client.patchFramework('job', { metadata: { namespace: 'default' } });
    await client.deleteFramework('job', 'default');
    await client.deleteSecret('credentials', 'default');
    assert.ok(requests.every((request) => request.namespace === 'default'));
  });
}

test('poller-generated events retain the snapshot namespace', () => {
  const utils = require('../poller/utils');
  const oldNamespace = process.env.PAI_NAMESPACE;
  process.env.PAI_NAMESPACE = 'other';
  try {
    for (const namespace of [undefined, 'default', 'historical']) {
      const event = utils.generateClusterEventUpdate({
        getName: () => 'job',
        getSnapshot: () => ({ metadata: { namespace } }),
      }, 'Warning', 'Failed', 'failure');
      assert.equal(JSON.parse(event.event).metadata.namespace, namespace || 'ltp');
    }
  } finally {
    if (oldNamespace === undefined) delete process.env.PAI_NAMESPACE;
    else process.env.PAI_NAMESPACE = oldNamespace;
  }
});

test('snapshot requests and add-on cleanup preserve historical namespaces', () => {
  const deletions = [];
  const context = {
    module: { exports: {} },
    require(name) {
      if (name === '@dbc/common/logger') return {};
      if (name === '@dbc/common/k8s') return {
        deleteSecret: async (name, namespace) => deletions.push({ name, namespace }),
      };
      if (name === 'lodash') return require('lodash');
      if (name === 'zlib') return require('node:zlib');
      if (name === 'js-yaml' || name === 'json-merge-patch') return {};
      throw new Error(`Unexpected dependency ${name}`);
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../common/framework.js'), 'utf8'), context);
  const { Snapshot, AddOns } = context.module.exports;
  const snapshot = new Snapshot(JSON.stringify({
    metadata: { name: 'job', namespace: 'historical' },
  }));
  assert.equal(snapshot.getRequest(false).metadata.namespace, 'historical');
  const secret = (name) => JSON.stringify({ metadata: { name, namespace: 'historical' } });
  const addOns = new AddOns(secret('config'), secret('extension'), null, secret('registry'), secret('token'));
  addOns.silentDelete();
  assert.deepEqual(deletions, ['config', 'extension', 'registry', 'token'].map((name) => ({
    name, namespace: 'historical',
  })));
});
