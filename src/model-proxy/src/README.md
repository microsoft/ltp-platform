# Instruction of model-proxy

## Overview

Model-proxy is a proxy service to forward requests from clients to different model jobs in LTP cluster. With one base url, client can access different models by specifying different model name in the request path, `model-proxy` service will forward the request to corresponding model job. If there are multiple jobs which are serving the same model, `model-proxy` will do load balancing among these jobs.

Workflow:

1. Client sends request to `model-proxy` service to list all models by `/v1/models` endpoint.
   - During the list request, `model-proxy` will query LTP REST server to get all model serving jobs which the user can access, and then list all models which are being served by these jobs.

2. Client sends request to `model-proxy` service to access a specific model by openai sepc api request format, e.g. `POST /v1/chat/completions` with request body containing model name.
   - During the access request, `model-proxy` will query LTP REST server to get all model serving jobs which are serving the requested model, and then forward the request to one of these jobs. If there are multiple jobs, `model-proxy` will do load balancing among these jobs.

## Configuration

`/healthz` is public. Model discovery and POST completion requests require
`Authorization` and are routed using REST-authorized model jobs. Discovery
follows no redirects. Job details must supply a unicast container IP and numeric
HTTP port. Restrict allowed workload networks via cluster egress policy.

Set positive integers under `model-proxy` in `services-configuration.yaml`.
Missing settings use these defaults. Invalid settings, including `concurrency`
above `max-concurrency`, fail validation and startup rather than being clamped.

| Setting | Environment | Default | Scope |
| --- | --- | ---: | --- |
| `max-request-bytes` | `MAX_REQUEST_BYTES` | 134217728 (128 MiB) | Each POST completion request; excess returns 413. Inference responses are not capped. |
| `max-discovery-response-bytes` | `MAX_DISCOVERY_RESPONSE_BYTES` | 67108864 (64 MiB) | Each upstream discovery response; an oversized job list fails discovery, while an oversized job detail, config or model list skips that job. |
| `concurrency` | `FETCH_JOB_CONCURRENCY` | 10 | Workers per discovery lookup. |
| `max-concurrency` | `MAX_FETCH_JOB_CONCURRENCY` | 256 | Upper bound on configured workers, not a global worker pool. |

The proxy reads bodies on demand. Concurrent requests and lookups can each
consume their own limits; size these settings for available memory.

### Requirements 

- LTP model serving jobs should be deployed in the LTP cluster, and names of these jobs must include `model-serving`.

- LTP model serving jobs should support openai spec api, e.g. `/v1/chat/completions` endpoint. 
   * The endpoints should use the first taskrole's ip and port.
   * The api key which is configured in model-proxy service should be supported by these endpoints. So if users want to make their model serving jobs accessible by model-proxy, they need to configure the same api key in their jobs, which will be provided by the cluster admin.

### Binary configuration

Model-proxy binary can be configured by flags:

- `--port`: the port that model-proxy service listens on, default is 9999
- `--retry`: the retry times when forwarding request to model job, default is 5
- `--logdir`: the directory to store log files, default is `./logs`
- `--modelkey`: the key which is used to request model serving jobs in the LTP cluster.

### Service configuration

```yaml
model-proxy:  
    port: 9999
    retry: 5
    modelkey: "ABCD1234"  # the api key to access model serving jobs
```
