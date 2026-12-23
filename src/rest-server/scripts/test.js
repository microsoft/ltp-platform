// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const { spawnSync } = require('node:child_process');

// Show both sets of diagnostics in one run and fail if either check fails.
for (const command of ['npm run lint', 'nyc npm run mocha']) {
  const result = spawnSync(command, { shell: true, stdio: 'inherit' });
  if (result.error) throw result.error;
  if (result.signal) process.kill(process.pid, result.signal);
  if (result.status !== 0) process.exitCode = result.status ?? 1;
}
