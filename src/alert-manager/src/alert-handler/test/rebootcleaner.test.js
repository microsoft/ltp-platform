// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

test('finished reboot pods are deleted from the default namespace', async () => {
  const deletions = [];
  const api = {
    listNamespacedPod: async () => ({
      items: [
        {
          metadata: { name: 'node-rebooter-test' },
          status: {
            containerStatuses: [{ state: { terminated: { reason: 'ContainerStatusUnknown' } } }],
          },
        },
      ],
    }),
    deleteNamespacedPod: async (parameters) => {
      deletions.push({ ...parameters });
    },
  };
  const k8s = {
    KubeConfig: class {
      loadFromDefault() {}
      makeApiClient() {
        return api;
      }
    },
  };
  const context = {
    module: { exports: {} },
    require(name) {
      if (name === '@kubernetes/client-node') return k8s;
      if (name === '@alert-handler/common/logger') return { info() {}, error() {} };
      throw new Error(`Unexpected dependency: ${name}`);
    },
  };
  const source = readFileSync(path.join(__dirname, '../controllers/rebootcleaner.js'), 'utf8');
  vm.runInNewContext(source, context, { filename: 'controllers/rebootcleaner.js' });

  context.module.exports.cleanFinishedRebootPods();
  await new Promise(setImmediate);

  assert.deepEqual(deletions, [{ name: 'node-rebooter-test', namespace: 'default' }]);
});
