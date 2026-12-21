// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

// module dependencies

const authnConfig = require('@pai/config/authn');
const { createHash, randomBytes } = require('crypto');
const querystring = require('querystring');
const axios = require('axios');
const createError = require('@pai/utils/error');
const jwt = require('jsonwebtoken');
const {
  getLoginRedirect,
  getFromRedirect,
} = require('@pai/utils/oidcRedirect');
const { ManagedIdentityCredential } = require('@azure/identity');

let managedIdentityCredential;

// The IdP returns state by cross-site form POST. Bind the entire value to
// the initiating browser without sharing server-side sessions across replicas.
const stateCookie = { secure: true, httpOnly: true, sameSite: 'none', path: '/' };
const statePrefix = '__Host-pai-oidc-';
const stateDigest = (state) => createHash('sha256').update(state).digest('hex');

const requestAuthCode = async (req, res, next) => {
  let state;
  try {
    state = {
      nonce: randomBytes(32).toString('hex'),
      redirect: getLoginRedirect(req.query.redirect_uri),
      from: getFromRedirect(req.query.from),
    };
  } catch (error) {
    return next(createError.unknown(error));
  }
  const clientId = authnConfig.OIDCConfig.clientID;
  const responseType = 'code';
  const redirectUri = authnConfig.OIDCConfig.redirectUrl;
  const responseMode = 'form_post';
  let scope = `openid offline_access https://${authnConfig.OIDCConfig.msgraph_host}/user.read`;
  if (authnConfig.groupConfig.groupDataSource === 'ms-graph') {
    scope = `${scope} https://${authnConfig.OIDCConfig.msgraph_host}/directory.read.all`;
  }
  const requestURL = authnConfig.OIDCConfig.authorization_endpoint;
  const serialized = JSON.stringify(state);
  const pending = Object.keys(req.cookies || {}).filter((key) =>
    key.startsWith(statePrefix),
  );
  const limit = authnConfig.OIDCConfig.nonceMaxAmount ?? 10;
  for (const name of pending.slice(0, Math.max(0, pending.length + 1 - limit))) {
    res.clearCookie(name, stateCookie);
  }
  res.cookie(statePrefix + state.nonce, stateDigest(serialized), {
    ...stateCookie,
    maxAge: (authnConfig.OIDCConfig.nonceLifetime ?? 3600) * 1000,
  });
  return res.redirect(
    `${requestURL}?` +
      querystring.stringify({
        client_id: clientId,
        response_type: responseType,
        redirect_uri: redirectUri,
        response_mode: responseMode,
        scope: scope,
        state: serialized,
      }),
  );
};

const requestTokenWithCode = async (req, res, next) => {
  try {
    let state;
    if (req.body && typeof req.body.state === 'string') {
      try {
        state = JSON.parse(req.body.state);
      } catch (error) {
        // Handle malformed JSON like a missing or non-string form field.
        state = null;
      }
    }
    if (
      !state ||
      typeof state !== 'object' ||
      Array.isArray(state) ||
      typeof state.redirect !== 'string' ||
      typeof state.nonce !== 'string' ||
      !/^[a-f0-9]{64}$/.test(state.nonce)
    ) {
      throw createError(
        'Bad Request',
        'InvalidOidcState',
        'OIDC state must include a redirect URL and nonce.',
      );
    }
    // State is client-controlled, so validate before exchanging the code.
    req.returnBackURI = getLoginRedirect(state.redirect);
    req.fromURI = getFromRedirect(state.from);
    const authCode = req.body.code;
    if (typeof authCode !== 'string' || !authCode.trim()) {
      throw createError(
        'Bad Request',
        'InvalidOidcCode',
        'OIDC callback requires a single authorization code.',
      );
    }
    const cookieName = statePrefix + state.nonce;
    if (req.cookies?.[cookieName] !== stateDigest(req.body.state)) {
      throw createError(
        'Bad Request',
        'InvalidOidcState',
        'Invalid or expired OIDC state.',
      );
    }
    res.clearCookie(cookieName, stateCookie);
    let scope = `https://${authnConfig.OIDCConfig.msgraph_host}/user.read`;
    if (authnConfig.groupConfig.groupDataSource === 'ms-graph') {
      scope = `${scope} https://${authnConfig.OIDCConfig.msgraph_host}/directory.read.all`;
    }
    const clientId = authnConfig.OIDCConfig.clientID;
    const redirectUri = authnConfig.OIDCConfig.redirectUrl;
    const grantType = 'authorization_code';
    const requestUrl = authnConfig.OIDCConfig.token_endpoint;
    const credentialType = authnConfig.OIDCConfig.credentialType;
    const data = {
      client_id: clientId,
      scope: scope,
      code: authCode,
      redirect_uri: redirectUri,
      grant_type: grantType,
    };
    if (credentialType === 'managedIdentity') {
      if (!managedIdentityCredential) {
        managedIdentityCredential = new ManagedIdentityCredential({
          clientId: authnConfig.OIDCConfig.managedIdentity.clientID,
        });
      }
      const token = await managedIdentityCredential.getToken(
        'api://AzureADTokenExchange/.default',
      );
      if (!token || !token.token) {
        throw createError(
          'Internal Server Error',
          'ManagedIdentityTokenError',
          'Failed to acquire a managed identity assertion.',
        );
      }
      data.client_assertion_type =
        'urn:ietf:params:oauth:client-assertion-type:jwt-bearer';
      data.client_assertion = token.token;
    } else if (credentialType === 'clientSecret') {
      data.client_secret = authnConfig.OIDCConfig.clientSecret;
    } else if (credentialType === 'certificate') {
      const privateKey = authnConfig.OIDCConfig.privateKey;
      const publicKey = authnConfig.OIDCConfig.publicKey;

      // Define the JWT payload
      const payload = {
        aud: authnConfig.OIDCConfig.token_endpoint,
        iss: clientId,
        sub: clientId,
        jti: Math.random().toString(36).substring(2),
        exp: Math.floor(Date.now() / 1000) + 60 * 10, // Token expires in 10 minutes
      };

      // Define the JWT headers
      const headers = {
        alg: 'RS256',
        typ: 'JWT',
        x5t: Buffer.from(authnConfig.OIDCConfig.thumbprint, 'hex').toString(
          'base64url',
        ),
        x5c: [publicKey],
      };

      // Sign the JWT
      data.client_assertion_type =
        'urn:ietf:params:oauth:client-assertion-type:jwt-bearer';
      data.client_assertion = jwt.sign(payload, privateKey, {
        algorithm: 'RS256',
        header: headers,
      });
    } else {
      throw createError(
        'Internal Server Error',
        'InvalidOidcCredentialType',
        'Unsupported OIDC credential type.',
      );
    }
    const response = await axios.post(requestUrl, querystring.stringify(data));
    req.undecodedIDToken = response.data.id_token;
    req.IDToken = jwt.decode(response.data.id_token);
    req.undecodedAccessToken = response.data.access_token;
    req.accessToken = jwt.decode(response.data.access_token);
    req.undecodedRefreshToken = response.data.refresh_token;
    req.refreshToken = jwt.decode(response.data.refresh_token);
    next();
  } catch (error) {
    return next(createError.unknown(error));
  }
};

const parseTokenData = async (req, res, next) => {
  try {
    const email = req.accessToken.upn
      ? req.accessToken.upn
      : req.accessToken.email
        ? req.accessToken.email
        : req.accessToken.unique_name;
    const userBasicInfo = {
      email: email,
      username: email.substring(0, email.lastIndexOf('@')),
      oid: req.accessToken.oid,
    };
    req.username = userBasicInfo.username;
    req.userData = userBasicInfo;
    next();
  } catch (error) {
    return next(createError.unknown(error));
  }
};

const signoutAzureAD = async (req, res, next) => {
  res.redirect(authnConfig.OIDCConfig.destroySessionUrl);
};

// module exports
module.exports = {
  requestAuthCode,
  requestTokenWithCode,
  parseTokenData,
  signoutAzureAD,
};
