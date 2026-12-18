// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

for (const namespace of ['', 'default', 'other']) {
  test(`finished reboot pods ignore namespace env ${namespace || '(unset)'}`, async () => {
    const deletions = [];
    const lists = [];
    const api = {
      listNamespacedPod: async (parameters) => {
        lists.push(parameters.namespace);
        return {
          items: [
            {
              metadata: { name: 'node-rebooter-test' },
              status: {
                containerStatuses: [{ state: { terminated: { reason: 'ContainerStatusUnknown' } } }],
              },
            },
          ],
        };
      },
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
      process: { env: { PAI_NAMESPACE: namespace } },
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

    assert.deepEqual(lists, ['ltp']);
    assert.deepEqual(deletions, [{ name: 'node-rebooter-test', namespace: 'ltp' }]);
  });
}
