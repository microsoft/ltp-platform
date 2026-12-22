// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = global.it || require('node:test');

const error = (_, code) => Object.assign(new Error(code), { code });
error.unknown = (err) => err;

function load(file, mocks = {}, env = process.env) {
  const mod = {};
  const source = fs.readFileSync(require.resolve('../src/' + file), 'utf8');
  const dependencies = {
    '@pai/utils/error': error,
    '@pai/config/logger': { error: () => {} },
    '@pai/middlewares/v2/asyncHandler': (fn) => fn,
    ...mocks,
  };
  vm.compileFunction(source, ['module', 'require', 'process'])(
    mod,
    (name) => name in dependencies ? dependencies[name] : require(name),
    { env },
  );
  return mod.exports;
}

test('framework writes use only the service token and never follow redirects or expose Axios errors', async () => {
  const token = require('node:crypto').randomBytes(32).toString('hex');
  const requests = [];
  const client = (value) => load('models/v2/job/write-merger', {
    '@pai/config/launcher': { writeMergerUrl: 'http://merger.example' },
    '@pai/utils/error': (status, code, message) => Object.assign(new Error(message), { status }),
    axios: async (options) => {
      requests.push(options);
      if (requests.length === 3) throw { response: { status: 307 }, config: options };
      if (requests.length === 4) throw Object.assign(new Error(token), { config: options });
      if (requests.length === 5) return { status: 401, data: { message: `Bearer ${token}` } };
      return { status: 200 };
    },
  }, { WRITE_MERGER_TOKEN: value });
  for (const invalid of [undefined, '', ' ', 'invalid']) {
    assert.throws(() => client(invalid), /Missing or invalid WRITE_MERGER_TOKEN/);
  }
  const write = client(token);
  for (const method of ['PUT', 'PATCH']) {
    await write(method, 'job', { spec: {} });
    const request = requests[requests.length - 1];
    assert.equal(request.url, 'http://merger.example/api/v1/frameworkRequest/job');
    assert.equal(request.headers.Authorization, `Bearer ${token}`);
    assert.equal(request.headers['Content-Type'],
      method === 'PATCH' ? 'application/merge-patch+json' : 'application/json');
    assert.equal(request.maxRedirects, 0);
    assert.equal(request.proxy, false);
    assert.ok(!JSON.stringify(request.data).includes(token));
  }
  for (const method of ['PUT', 'PATCH']) {
    await assert.rejects(write(method, 'job', {}), (err) =>
      err.status === 502 && !err.config && !err.message.includes(token));
  }
  await assert.rejects(write('PUT', 'job', {}), (err) =>
    err.status === 401 && !err.message.includes(token));
});

test('startup requires an explicit JWT_SECRET and preserves valid strings', () => {
  const source = fs.readFileSync(require.resolve('../src/config/index'), 'utf8');
  const schema = {
    validate: (value) => ({ value }),
  };
  for (const method of ['object', 'string', 'valid', 'default', 'number',
    'integer', 'min', 'max', 'required', 'description']) {
    schema[method] = () => schema;
  }
  const read = (env) => {
    const mod = {};
    const deps = { joi: schema, dotenv: { config() {} }, mustache: {}, 'fs-extra': {} };
    const localRequire = Object.assign((name) => deps[name], { extensions: {} });
    vm.compileFunction(source, ['module', 'require', 'process'])(mod, localRequire, { env });
    return mod.exports;
  };
  for (const value of [undefined, null, false, 123, '', '  \n\t', 'private\0value']) {
    assert.throws(() => read({ JWT_SECRET: value }), {
      message: 'JWT_SECRET must be a non-blank string without NUL characters',
    });
  }
  const value = '  quoted: # "test"  ';
  assert.equal(read({ JWT_SECRET: value }).jwtSecret, value);
});

test('startup logs only the listening port, not the configuration', async () => {
  const calls = [];
  await load('server', {
    'module-alias/register': {},
    '@pai/config': { serverPort: 8000, other: 'private-setting' },
    '@pai/config/kubernetes': { initPromise: Promise.resolve() },
    '@pai/config/express': { listen: (port, ready) => ready() },
    '@pai/config/logger': { info: (...args) => calls.push(args) },
  });
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1], 8000);
});

test('OIDC accepts only scalar callback fields and HTTP(S) portal navigation', async () => {
  const before = process.env.WEBPORTAL_URL;
  try {
    process.env.WEBPORTAL_URL = 'https://portal.example';
    const redirects = load('utils/oidcRedirect');
    assert.throws(() => redirects.getFromRedirect('blob:https://portal.example/id'), {
      code: 'InvalidOidcRedirect',
    });
    const { requestTokenWithCode } = load('controllers/v2/azureAD', {
      '@pai/utils/oidcRedirect': redirects,
      '@pai/config/authn': {},
      '@azure/identity': {},
      axios: {},
      jsonwebtoken: {},
    });
    const state = JSON.stringify({ redirect: redirects.getLoginRedirect(), nonce: 'a'.repeat(64) });
    for (const body of [{ state: [state] }, { state, code: ['sample'] }]) {
      const failure = await requestTokenWithCode({ body }, {}, (e) => e);
      assert.equal(failure.code, Array.isArray(body.state) ? 'InvalidOidcState' : 'InvalidOidcCode');
    }
  } finally {
    if (before === undefined) delete process.env.WEBPORTAL_URL;
    else process.env.WEBPORTAL_URL = before;
  }
});

test('OIDC binds state to its initiating browser before token exchange', async () => {
  const cookies = {};
  const exchanges = [];
  const controller = load('controllers/v2/azureAD', {
    '@pai/config/authn': {
      OIDCConfig: {
        authorization_endpoint: 'https://idp.example/auth',
        nonceLifetime: 600,
        nonceMaxAmount: 2,
        credentialType: 'clientSecret',
      },
      groupConfig: {},
    },
    '@pai/utils/oidcRedirect': {
      getLoginRedirect: () => 'https://portal.example/index.html',
      getFromRedirect: (value) => value,
    },
    '@azure/identity': {},
    axios: { post: async () => { exchanges.push(true); return { data: {} }; } },
    jsonwebtoken: { decode() {} },
  });
  const res = {
    cookie(name, value, options) {
      assert.match(name, /^__Host-pai-oidc-/);
      assert.deepEqual(options, { secure: true, httpOnly: true, sameSite: 'none', path: '/', maxAge: 600000 });
      cookies[name] = value;
    },
    clearCookie(name) { delete cookies[name]; },
    redirect: (url) => new URL(url).searchParams.get('state'),
  };
  const login = () => controller.requestAuthCode({ query: {}, cookies }, res, assert.fail);
  const callback = (state, jar) =>
    controller.requestTokenWithCode({ body: { state, code: 'sample' }, cookies: jar }, res, (e) => e);
  const evicted = await login();
  const state = await login();
  const other = await login();
  assert.equal((await callback(evicted, cookies)).code, 'InvalidOidcState');
  assert.notEqual(state, other);
  assert.equal((await callback(state, {})).code, 'InvalidOidcState');
  const changed = JSON.stringify({ ...JSON.parse(state), from: '/jobs' });
  assert.equal((await callback(changed, cookies)).code, 'InvalidOidcState');
  assert.equal(exchanges.length, 0);
  assert.equal(await callback(state, cookies), undefined);
  assert.equal((await callback(state, cookies)).code, 'InvalidOidcState');
  assert.equal(await callback(other, cookies), undefined);
  assert.equal(exchanges.length, 2);
});

test('log manager validates alternate node addresses and never follows redirects', async () => {
  const calls = [];
  const attempt = { attemptId: 0, containerNodeName: 'worker' };
  const record = async (url, options) => {
    calls.push([url, options.maxRedirects]);
    return { data: {} };
  };
  const mocks = {
    '@pai/config/launcher': { logServer: 'log_manager', logManagerPort: '8080' },
    '@pai/config/paiConfig': { machineList: [{ nodename: 'worker', hostip: '192.0.2.1' }] },
    '@pai/models/kubernetes/kubernetes': {
      getNodes: async () => {
        throw new Error('Node lookup unavailable');
      },
    },
    '@pai/models/v2/task': { get: async () => ({ data: { attempts: [attempt] } }) },
    '@pai/models/v2/utils/name': { encodeName: (name) => name },
    '@azure/storage-blob': {},
    axios: {
      post: (url, body, options) => record(url, options),
      get: record,
    },
  };
  mocks['@pai/utils/logStorage'] = load('utils/logStorage', mocks);
  const model = load('models/v2/job/log', mocks);
  const list = () => model.getLogListFromLogServer('job', 0, 'role', 0, 0);
  await list();
  assert.deepEqual(calls, [
    ['http://192.0.2.1:8080/api/v1/tokens', 0],
    ['http://192.0.2.1:8080/api/v1/logs', 0],
  ]);
  calls.length = 0;
  attempt.containerIp = '192.0.2.1';
  await list();
  assert.equal(calls.length, 2);
  calls.length = 0;
  attempt.containerIp = '192.0.2.4';
  await assert.rejects(list(), /Node lookup unavailable/);
  mocks['@pai/models/kubernetes/kubernetes'].getNodes = async () => ({
    items: [
      {
        metadata: { name: 'worker' },
        status: {
          addresses: [
            { type: 'InternalIP', address: '192.0.2.4' },
            { type: 'ExternalIP', address: '192.0.2.2' },
          ],
        },
      },
      {
        metadata: { name: 'dynamic' },
        status: { addresses: [{ type: 'InternalIP', address: '192.0.2.3' }] },
      },
    ],
  });
  for (const ip of ['worker.example', '192.0.2.2', '192.0.2.3']) {
    attempt.containerIp = ip;
    await assert.rejects(list(), { code: 'NoTaskLogError' });
  }
  assert.equal(calls.length, 0);
  attempt.containerIp = '192.0.2.4';
  await list();
  assert.deepEqual(calls, [
    ['http://192.0.2.4:8080/api/v1/tokens', 0],
    ['http://192.0.2.4:8080/api/v1/logs', 0],
  ]);
  attempt.containerNodeName = 'dynamic';
  await assert.rejects(list(), { code: 'NoTaskLogError' });
  attempt.containerIp = '192.0.2.3';
  await list();
  assert.equal(calls.length, 4);
  assert.equal(calls[2][0], 'http://192.0.2.3:8080/api/v1/tokens');
});

test('tail logs use the configured container and generated SAS shape only', async () => {
  const calls = [];
  const mocks = {
    '@pai/config/launcher': {
      logAzureStorageAccount: 'example',
      logAzureStorageContainerName: 'job-logs',
    },
    statuses: () => 206,
    '@azure/storage-blob': {
      ContainerClient: class {
        constructor(url) {
          calls.push(new URL(url).pathname);
        }
        getBlobClient() {
          return {
            getProperties: async () => ({ contentLength: 20000 }),
            downloadToBuffer: async (offset, size) => [offset, size],
          };
        }
      },
    },
  };
  mocks['@pai/utils/logStorage'] = load('utils/logStorage', mocks);
  const { getTailLog } = load('controllers/internal/tail-log', mocks);
  const url = '/log?sv=1&st=1&se=2&spr=https&sr=c&sp=r&sig=sample';
  const logName = 'job-pod-1.stdout.log.0';
  const res = { status: () => ({ send: (data) => calls.push(data) }) };
  await getTailLog({ url, params: { logName } }, res);
  for (const req of [
    { url, params: { logName: 'unrelated.log' } },
    { url: url + '&sp=r', params: { logName } },
    { url: '/log', params: { logName } },
  ]) {
    await assert.rejects(getTailLog(req, res), { code: 'InvalidTailLog' });
  }
  assert.deepEqual(calls, ['/job-logs', [3616, 16384]]);
});
