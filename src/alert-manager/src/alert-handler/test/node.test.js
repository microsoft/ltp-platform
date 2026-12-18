// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(path.join(__dirname, '../controllers/node.js'), 'utf8');
const notFound = () => Object.assign(new Error('Not found'), { code: 404 });

const existingPod = (phase) => ({
  metadata: { uid: 'old-pod', labels: { 'created-by': 'alert-handler' } },
  spec: { nodeSelector: { 'kubernetes.io/hostname': 'node-a' } },
  status: { phase },
});

const request = (...nodes) => ({
  body: {
    alerts: nodes.map((nodeName) => ({ status: 'firing', labels: { node_name: nodeName } })),
  },
});

function loadController(overrides = {}, namespace = '') {
  const calls = [];
  const defaults = {
    readNamespacedPod: async () => {
      throw notFound();
    },
    patchNode: async () => ({}),
    listPodForAllNamespaces: async () => ({
      items: ['node-a', 'node-b'].map((nodeName) => ({
        metadata: {
          name: `log-manager-${nodeName}`,
          namespace: 'ltp',
          ownerReferences: [{ kind: 'DaemonSet' }],
        },
        spec: { nodeName },
      })),
    }),
    deleteNamespacedPod: async () => ({}),
    createNamespacedPod: async () => ({}),
  };
  const api = Object.fromEntries(
    Object.entries({ ...defaults, ...overrides }).map(([method, handler]) => [
      method,
      (...args) => {
        calls.push({ method, args });
        return handler(...args);
      },
    ]),
  );
  const k8s = {
    KubeConfig: class {
      loadFromDefault() {}
      makeApiClient() {
        return api;
      }
    },
    Exec: class {
      async exec() {}
    },
    PatchStrategy: { StrategicMergePatch: 'strategic' },
    setHeaderOptions: () => ({}),
  };
  const logger = { info() {}, warn() {}, error() {}, log() {} };
  const context = {
    module: { exports: {} },
    require(name) {
      if (name === '@kubernetes/client-node') return k8s;
      if (name === '@alert-handler/common/logger') return logger;
      if (name === 'crypto') return require('node:crypto');
      throw new Error(`Unexpected dependency: ${name}`);
    },
    process: { env: { PAI_NAMESPACE: namespace }, stdout: {}, stderr: {}, stdin: {} },
    console: { error() {} },
    setTimeout: (callback) => queueMicrotask(callback),
  };
  vm.runInNewContext(source, context, { filename: 'controllers/node.js' });
  return {
    rebootNodes: context.module.exports.rebootNodes,
    calls,
    callsTo: (method) => calls.filter((call) => call.method === method),
  };
}

function response() {
  return {
    status(code) {
      this.code = code;
      return this;
    },
    json(body) {
      this.body = body;
      return this;
    },
  };
}

test('duplicate firing alerts create one MCR reboot pod after cordoning', async () => {
  const controller = loadController();
  const req = request('node-a', 'node-a');
  req.body.alerts.push({ status: 'resolved', labels: { node_name: 'node-b' } });
  req.body.alerts.push({ status: 'firing', labels: {} });
  const res = response();

  await controller.rebootNodes(req, res);

  assert.equal(res.code, 200);
  assert.equal(controller.callsTo('patchNode').length, 1);
  const creates = controller.callsTo('createNamespacedPod');
  assert.equal(creates.length, 1);
  const pod = creates[0].args[0].body;
  assert.equal(creates[0].args[0].namespace, 'ltp');
  assert.equal(pod.spec.containers[0].image, 'mcr.microsoft.com/mirror/docker/library/busybox:1.35');
  assert.equal(pod.spec.nodeSelector['kubernetes.io/hostname'], 'node-a');
  assert.ok(controller.calls.indexOf(controller.callsTo('patchNode')[0]) < controller.calls.indexOf(creates[0]));
});

test('reboot actions ignore namespace env and leave historical pods alone', async () => {
  const controller = loadController({
    listPodForAllNamespaces: async () => ({
      items: ['default', 'ltp'].map((namespace) => ({
        metadata: { name: `${namespace}-workload`, namespace },
        spec: { nodeName: 'node-a' },
      })),
    }),
  }, 'default');
  const res = response();

  await controller.rebootNodes(request('node-a'), res);

  assert.equal(res.code, 200);
  const read = controller.callsTo('readNamespacedPod')[0].args[0];
  assert.equal(read.namespace, 'ltp');
  const deletion = controller.callsTo('deleteNamespacedPod')[0].args[0];
  assert.equal(deletion.namespace, 'ltp');
  assert.equal(deletion.name, 'ltp-workload');
  assert.equal(controller.callsTo('deleteNamespacedPod').length, 1);
  const creation = controller.callsTo('createNamespacedPod')[0].args[0];
  assert.equal(creation.namespace, 'ltp');
  assert.equal(creation.body.metadata.namespace, 'ltp');
});

test('a failed node returns 500 and names only failed nodes', async () => {
  const controller = loadController({
    createNamespacedPod: async ({ body }) => {
      if (body.spec.nodeSelector['kubernetes.io/hostname'] === 'node-a') {
        throw new Error('Pod creation failed');
      }
    },
  });
  const res = response();

  await controller.rebootNodes(request('node-a', 'node-b'), res);

  assert.equal(res.code, 500);
  assert.equal(res.body.message, 'Failed to trigger reboot for nodes: node-a');
  assert.equal(controller.callsTo('createNamespacedPod').length, 2);
});

test('an existing running reboot pod is not drained or recreated', async () => {
  const controller = loadController({ readNamespacedPod: async () => existingPod('Running') });
  const res = response();

  await controller.rebootNodes(request('node-a'), res);

  assert.equal(res.code, 200);
  assert.equal(controller.calls.length, 1);
});

test('a completed pod is deleted by UID and disappears before a new reboot', async (t) => {
  for (const phase of ['Succeeded', 'Failed']) {
    await t.test(phase, async () => {
      let reads = 0;
      const controller = loadController({
        readNamespacedPod: async () => {
          if (++reads <= 2) return existingPod(phase);
          throw notFound();
        },
      });
      const res = response();

      await controller.rebootNodes(request('node-a'), res);

      assert.equal(res.code, 200);
      assert.equal(reads, 3);
      const removal = controller.callsTo('deleteNamespacedPod')[0];
      assert.equal(removal.args[0].namespace, 'ltp');
      assert.equal(removal.args[0].body.preconditions.uid, 'old-pod');
      assert.ok(controller.calls.indexOf(removal) < controller.calls.indexOf(controller.callsTo('patchNode')[0]));
      assert.equal(controller.callsTo('createNamespacedPod').length, 1);
    });
  }
});

test('a completed pod already removed by another actor does not block reboot', async () => {
  let reads = 0;
  const controller = loadController({
    readNamespacedPod: async () => {
      if (++reads === 1) return existingPod('Succeeded');
      throw notFound();
    },
    deleteNamespacedPod: async () => {
      throw notFound();
    },
  });
  const res = response();

  await controller.rebootNodes(request('node-a'), res);

  assert.equal(res.code, 200);
  assert.equal(controller.callsTo('createNamespacedPod').length, 1);
});

test('a pod stuck terminating times out without cordoning or creating another pod', async () => {
  const controller = loadController({ readNamespacedPod: async () => existingPod('Failed') });
  const res = response();

  await controller.rebootNodes(request('node-a'), res);

  assert.equal(res.code, 500);
  assert.equal(controller.callsTo('readNamespacedPod').length, 31);
  assert.equal(controller.callsTo('patchNode').length, 0);
  assert.equal(controller.callsTo('createNamespacedPod').length, 0);
});

test('unrelated or terminating active pods are not deleted or reported as a new reboot', async (t) => {
  for (const kind of ['unrelated', 'terminating']) {
    await t.test(kind, async () => {
      const pod = existingPod('Running');
      if (kind === 'unrelated') pod.metadata.labels = {};
      else pod.metadata.deletionTimestamp = '2026-12-04T00:00:00Z';
      const controller = loadController({ readNamespacedPod: async () => pod });
      const res = response();

      await controller.rebootNodes(request('node-a'), res);

      assert.equal(res.code, 500);
      assert.equal(controller.calls.length, 1);
    });
  }
});

test('API read errors do not proceed with destructive node actions', async () => {
  const controller = loadController({
    readNamespacedPod: async () => {
      throw Object.assign(new Error('Forbidden'), { code: 403 });
    },
  });
  const res = response();

  await controller.rebootNodes(request('node-a'), res);

  assert.equal(res.code, 500);
  assert.equal(controller.calls.length, 1);
});

test('concurrent requests for the same node share a single reboot attempt', async () => {
  let release;
  const controller = loadController({
    readNamespacedPod: () =>
      new Promise((resolve, reject) => {
        release = () => reject(notFound());
      }),
  });
  const first = response();
  const second = response();
  const pending = [controller.rebootNodes(request('node-a'), first), controller.rebootNodes(request('node-a'), second)];

  assert.equal(controller.callsTo('readNamespacedPod').length, 1);
  release();
  await Promise.all(pending);

  assert.equal(first.code, 200);
  assert.equal(second.code, 200);
  assert.equal(controller.callsTo('createNamespacedPod').length, 1);
});

test('failed attempts are cleared so a later request can retry', async () => {
  let attempts = 0;
  const controller = loadController({
    createNamespacedPod: async () => {
      if (++attempts === 1) throw new Error('Temporary failure');
    },
  });
  const first = response();
  const retry = response();

  await controller.rebootNodes(request('node-a'), first);
  await controller.rebootNodes(request('node-a'), retry);

  assert.equal(first.code, 500);
  assert.equal(retry.code, 200);
  assert.equal(attempts, 2);
});
