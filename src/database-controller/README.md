## Database Controller

See [here](../../docs/database_controller.md).

### Write Merger authentication

Write Merger is an internal service, not a browser API. All PUT, PATCH and POST
requests require a dedicated shared bearer token, never a user's credentials.
REST server writes and watcher/poller events use `application/json`; PATCH also accepts
`application/merge-patch+json`. Writes with `Origin` or `Sec-Fetch-Site` are
rejected. `GET /api/v1/ping` remains public. Deploy the database-controller
image and StatefulSet template together: framework-watcher and poller now use
`127.0.0.1` on the configured Write Merger port. `/watchEvents` accepts only
loopback connections. With `hostNetwork: true` this trusts the whole node,
not just this Pod. REST still uses the master address for `/frameworkRequest`.
The token authenticates membership in this group, not individual services.
The existing HTTP transport is unchanged; restrict access to trusted networks.

Both `paictl` start scripts require `get` and, on first use, `create` on Secrets
in the target namespace. The first start generates 32 random bytes and stores
them as 64 lowercase hex characters in the `token` key of the `write-merger-token`
Opaque Secret. Both scripts validate and reuse it. Only REST Server, Write Merger,
Framework Watcher and Poller receive `WRITE_MERGER_TOKEN` via `secretKeyRef`.
Do not put this value in service configuration, a ConfigMap or a command line.
Missing or invalid credentials prevent startup; malformed Secrets are not replaced.

For the initial upgrade, build **both** images and use the matching deployment
templates. Stop REST Server first, then Database Controller. Start Database
Controller, wait for readiness, then start REST Server. If reusing mutable
image tags, switch them while both services are stopped. Roll back both together.
Independent restarts preserve the Secret. For intentional rotation, stop both,
delete only the dedicated Secret, then start in the same order. If the Secret
is lost, restart both together: running processes do not reload environment values.

Offline checks: `node --test src/test/write-merger.test.js`.
