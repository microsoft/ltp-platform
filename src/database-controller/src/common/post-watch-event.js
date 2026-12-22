// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const fetch = require('node-fetch');
const { authorization } = require('@dbc/common/write-merger-auth');

module.exports = async function postWatchEvent(config, eventType, body) {
  const response = await fetch(
    `${config.writeMergerUrl}/api/v1/watchEvents/${eventType}`,
    {
      method: 'POST',
      body,
      headers: {
        'Content-Type': 'application/json',
        Authorization: authorization,
      },
      redirect: 'error',
      timeout: config.writeMergerConnectionTimeoutSecond * 1000,
    },
  ).catch(() => {
    throw new Error('Write Merger event request failed.');
  });
  if (!response.ok) {
    throw new Error(`Write Merger rejected event (HTTP ${response.status}).`);
  }
};
