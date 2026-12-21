See [swagger.yaml](./docs/swagger.yaml).

### Login and log access

OIDC form callbacks require one JSON `state` string and one authorization code.
Redirects use the configured portal index and same-origin HTTP(S) return pages.
Start login and receive the callback on the same HTTPS host. Each login sets
a host-only Secure, HttpOnly, SameSite=None cookie for the cross-site `form_post`.
It binds the full state to that browser for `AAD.nonceLifetime` seconds (default
3600) and is cleared before exchanging the code. `AAD.nonceMaxAmount` limits
pending logins per browser (default 10). In-flight logins without this
cookie must restart after rollout. Pylon and Webportal access logs omit query
strings; the portal completion URL still contains the token.

Log Manager uses the task's IPv4 host address, checked against the named
machine when available, and does not follow redirects. For nodes without a
layout address, REST needs permission to list Kubernetes nodes and must match
a current InternalIP. Removed nodes without a layout entry cannot serve historical
logs through this route. Azure tail requests use the configured log container and the
read-only HTTPS container SAS issued by the job log model. Azure validates the
signature and expiry. The SAS remains container-scoped.

Offline checks: `node --test test/offlineBoundaries.js`.
