// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = global.it || require('node:test').test;
const loadModule = require('./utils/loadModule');

const schema = new Proxy({}, {
  get: (_, property) => property === 'validate'
    ? (value) => ({ value })
    : () => schema,
});
const joi = new Proxy({}, { get: () => () => schema });

function loadJob(namespace) {
  const mocks = {
    '@pai/config/launcher': { enabledHived: true },
    '@pai/config/kubernetes': { apiserver: { uri: 'https://kubernetes.test' } },
    './runtime-env': { generateFrameworkEnv: () => ({}) },
    '@pai/utils/protocolSecret': { mask: (value) => value },
    '@pai/models/v2/utils/name': {
      convertName: (name) => name,
      encodeName: (name) => name,
    },
    '@pai/models/v2/utils/frameworkConverter': {
      getContainerPorts: () => ({}),
      convertState: () => 'RUNNING',
      convertAttemptState: () => 'RUNNING',
      generateExitDiagnostics: () => null,
      generateExitSpec: () => null,
    },
  };
  const context = {
    module: { exports: {} },
    require: (name) => mocks[name] || {},
    process: { env: { PAI_NAMESPACE: namespace } },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(
    path.join(__dirname, '../src/models/v2/job/k8s.js'), 'utf8',
  ), context);
  return {
    framework: (config) => {
      context.config = config;
      return vm.runInContext(
        'generateFrameworkDescription("user~job", "vc", null, config, "protocol", {}, {enabled: true})',
        context,
      );
    },
    secret: (...args) => {
      context.args = args;
      return vm.runInContext('getK8sSecretDef(...args)', context);
    },
    task: (...args) => {
      context.args = args;
      return vm.runInContext('convertTaskDetail(...args)', context);
    },
  };
}

for (const namespace of ['', 'default', 'other']) {
  const expected = 'ltp';
  test(`launcher and job resources ignore namespace env ${namespace || '(unset)'} and preserve explicit namespaces`, async () => {
    const launcher = loadModule('src/config/launcher.js', { joi }, {
      LAUNCHER_TYPE: 'k8s',
      HIVED_COMPUTING_DEVICE_ENVS: 'NVIDIA_VISIBLE_DEVICES',
      PAI_NAMESPACE: namespace,
    });
    for (const [resource, plural] of [
      ['framework', 'frameworks'], ['secret', 'secrets'], ['pod', 'pods'],
    ]) {
      const base = resource === 'framework'
        ? '/apis/frameworkcontroller.microsoft.com/v1'
        : '/api/v1';
      assert.equal(launcher[`${resource}Path`]('test'), `${base}/namespaces/${expected}/${plural}/test`);
      assert.equal(launcher[`${resource}Path`]('test', 'historical'), `${base}/namespaces/historical/${plural}/test`);
      assert.equal(launcher[`${resource}Path`]('test', 'default'), `${base}/namespaces/default/${plural}/test`);
    }
    assert.ok(launcher.frameworksPath().includes(`/namespaces/${expected}/`));
    assert.ok(launcher.secretsPath().includes(`/namespaces/${expected}/`));

    const job = loadJob(namespace);
    assert.equal(job.secret('credentials', {}).metadata.namespace, expected);
    assert.equal(job.secret('credentials', {}, 'Opaque', 'historical').metadata.namespace, 'historical');
    assert.equal(job.secret('credentials', {}, 'Opaque', 'default').metadata.namespace, 'default');
    const framework = job.framework({
      prerequisites: { dockerimage: { image: { uri: 'image:tag' } } },
      taskRoles: {
        worker: {
          dockerImage: 'image',
          entrypoint: 'true',
          instances: 1,
          resourcePerInstance: { gpu: 1, cpu: 1, memoryMB: 1024 },
        },
      },
    });
    assert.equal(framework.metadata.namespace, expected);
    assert.ok(!framework.spec.taskRoles[0].task.pod.spec.initContainers[0].env
      .some((env) => env.name === 'PAI_NAMESPACE'));
    const task = {
      index: 0,
      attemptStatus: { podName: 'worker-0', id: 0 },
      retryPolicyStatus: {},
    };
    const args = ['worker', task, 0, {}, 'user~job'];
    assert.equal((await job.task(...args)).hived.affinityGroupName, `${expected}/worker-0`);
    assert.equal((await job.task(...args, 'historical')).hived.affinityGroupName, 'historical/worker-0');
    assert.equal((await job.task(...args, 'default')).hived.affinityGroupName, 'default/worker-0');
  });

  test(`version and PVC requests ignore namespace env ${namespace || '(unset)'}`, async () => {
    const requests = [];
    const logger = { info() {}, warn() {}, error() {} };
    const kubernetes = {
      getClient: () => ({
        async get(url) {
          requests.push(url);
          return {
            status: 200,
            data: {
              items: [],
              metadata: { name: 'storage' },
              spec: {},
            },
          };
        },
      }),
    };
    const env = { PAI_NAMESPACE: namespace };
    loadModule('src/config/paiConfig.js', {
      joi,
      'js-yaml': {},
      lodash: { get: () => null },
      fs: { readFileSync: () => { throw new Error('No layout'); } },
      '@pai/config/logger': logger,
      '@pai/models/kubernetes/kubernetes': kubernetes,
    }, env);
    const storage = loadModule('src/models/v2/storage.js', {
      statuses: () => 200,
      '@pai/utils/error': () => new Error('Unexpected error'),
      '@pai/models/kubernetes/k8s-secret': {},
      '@pai/models/kubernetes/kubernetes': kubernetes,
      '@pai/config/logger': logger,
      '@pai/models/v2/user': {},
      'async-mutex': { Mutex: class { async runExclusive(fn) { return fn(); } } },
    }, env);
    await storage.list();
    await storage.get('storage');
    assert.deepEqual(requests, [
      `/api/v1/namespaces/${expected}/configmaps/pai-version`,
      `/api/v1/namespaces/${expected}/persistentvolumeclaims`,
      `/api/v1/namespaces/${expected}/persistentvolumeclaims/storage`,
    ]);
  });
}
