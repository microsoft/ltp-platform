// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const { timingSafeEqual } = require('crypto');

const token = process.env.WRITE_MERGER_TOKEN;
if (!/^[0-9a-f]{64}$/.test(token)) {
  throw new Error('Missing or invalid WRITE_MERGER_TOKEN');
}

const authorization = `Bearer ${token}`;
const expected = Buffer.from(authorization);

function authorized(header) {
  if (typeof header !== 'string') {
    return false;
  }
  const provided = Buffer.from(header);
  return (
    provided.length === expected.length && timingSafeEqual(provided, expected)
  );
}

module.exports = { authorization, authorized };
