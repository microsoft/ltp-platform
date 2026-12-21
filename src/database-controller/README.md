## Database Controller

See [here](../../docs/database_controller.md).

Write Merger is an internal service, not a browser API. REST server writes and
watcher/poller events use `application/json`; PATCH also accepts
`application/merge-patch+json`. Writes with `Origin` or `Sec-Fetch-Site` are
rejected. `GET /api/v1/ping` remains available. Deploy the database-controller
image and StatefulSet template together: framework-watcher and poller now use
`127.0.0.1` on the configured Write Merger port. `/watchEvents` accepts only
loopback connections. With `hostNetwork: true` this trusts the whole node,
not just this Pod. REST still uses the master address for `/frameworkRequest`.
These checks do **not** authenticate callers. Restrict network access to trusted services; enforcing
identity requires agreement on service credentials, verification, rotation
and rollout across all three clients.

Offline checks: `node --test src/test/write-merger.test.js`.
