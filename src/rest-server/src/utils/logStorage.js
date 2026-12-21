// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const launcher = require('@pai/config/launcher');
const createError = require('@pai/utils/error');

const getStorageUrl = () => {
  const account = launcher.logAzureStorageAccount;
  const container = launcher.logAzureStorageContainerName;
  if (
    typeof account !== 'string' ||
    !/^[a-z0-9]{3,24}$/.test(account) ||
    typeof container !== 'string' ||
    !/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(container)
  ) {
    throw createError(
      'Internal Server Error',
      'InvalidLogStorage',
      'Invalid Azure log storage configuration.',
    );
  }
  return `https://${account}.blob.core.windows.net`;
};

const isLogName = (name) =>
  typeof name === 'string' &&
  /^(?:job-[\w-]+\.(?:stdout|stderr|all)|runtime-app-[\w-]+)\.log\.\d+$/.test(name);

module.exports = { getStorageUrl, isLogName };
