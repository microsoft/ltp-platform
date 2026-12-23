// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

const globals = require('globals');
const neostandard = require('neostandard');
const prettier = require('eslint-plugin-prettier/recommended');

module.exports = [
  ...neostandard({ noStyle: true }),
  prettier,
  {
    files: ['**/*.js'],
    languageOptions: {
      sourceType: 'module',
      globals: { ...globals.node, ...globals.mocha },
    },
    plugins: {
      import: require('eslint-plugin-import'),
      node: require('eslint-plugin-node'),
    },
    rules: {
      'import/export': 'error',
      'import/first': 'error',
      'import/no-absolute-path': 'error',
      'import/no-duplicates': 'error',
      'import/no-named-default': 'error',
      'import/no-webpack-loader-syntax': 'error',
      'max-len': [
        'error',
        {
          code: 120,
          ignoreComments: true,
          ignoreStrings: false,
          ignoreTemplateLiterals: true,
        },
      ],
    },
  },
  {
    files: ['test/**/*.js'],
    languageOptions: {
      globals: {
        jwt: 'writable',
        mustache: 'writable',
        nock: 'writable',
        chai: 'writable',
        assert: 'writable',
        expect: 'writable',
        should: 'writable',
        server: 'writable',
        webhdfsUri: 'writable',
        launcherWebserviceUri: 'writable',
        etcdHosts: 'writable',
        yarnUri: 'writable',
        jobConfigTemplate: 'writable',
        frameworkDetailTemplate: 'writable',
        apiServerRootUri: 'writable',
      },
    },
  },
];
