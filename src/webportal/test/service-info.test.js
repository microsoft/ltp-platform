// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

for (const namespace of ['', 'default', 'other']) {
  test(`service view ignores namespace setting ${namespace || '(unset)'}`, async () => {
    let parameters;
    const mocks = {
      '@microsoft/openpai-js-sdk': {
        PAIV2: {
          OpenPAIClient: class {
            kubernetes = {
              getK8sNodes: async () => ({ items: [] }),
              getK8sPods: async (options) => {
                parameters = options;
                return { items: [] };
              },
            };
          },
        },
      },
      '../../user/user-auth/user-auth.component': { checkToken() {} },
      '../../job/loading/loading.component': {},
      '../../config/webportal.config.js': {
        restServerUri: '/rest-server/',
        paiNamespace: namespace,
      },
      '../../user/user-logout/user-logout.component': {},
    };
    const context = {
      URL,
      window: { location: { href: 'https://portal.test/', protocol: 'https:' } },
      require: (name) => {
        assert.ok(name in mocks, `Unexpected dependency ${name}`);
        return mocks[name];
      },
    };
    vm.createContext(context);
    const source = fs.readFileSync(path.join(
      __dirname, '../src/app/cluster-view/services/service-info.js',
    ), 'utf8').replace('export const getServiceView', 'const getServiceView');
    vm.runInContext(source, context);
    await vm.runInContext('getServiceView(() => {})', context);
    assert.equal(parameters.namespace, 'ltp');
    assert.equal(parameters.labelSelector, 'app');
  });
}
