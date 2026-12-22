// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const axios = require('axios');
const { writeMergerUrl } = require('@pai/config/launcher');
const createError = require('@pai/utils/error');

const token = process.env.WRITE_MERGER_TOKEN;
if (!/^[0-9a-f]{64}$/.test(token)) {
  throw new Error('Missing or invalid WRITE_MERGER_TOKEN');
}

module.exports = async function writeFramework(method, name, data) {
  let response;
  try {
    response = await axios({
      method,
      url: `${writeMergerUrl}/api/v1/frameworkRequest/${name}`,
      data,
      headers: {
        'Content-Type':
          method === 'PATCH' ? 'application/merge-patch+json' : 'application/json',
        Authorization: `Bearer ${token}`,
      },
      maxRedirects: 0,
      proxy: false,
    });
  } catch (error) {
    // Axios errors carry the request headers and must not escape this client.
    response = error.response;
  }
  if (!response || (response.status >= 300 && response.status < 400)) {
    throw createError(502, 'UnknownError', 'Write Merger request failed.');
  }
  if (response.status !== 200) {
    const message = response.data?.message;
    throw createError(
      response.status,
      'UnknownError',
      typeof message === 'string' && !message.includes(token)
        ? message
        : 'Write Merger request failed.',
    );
  }
};
