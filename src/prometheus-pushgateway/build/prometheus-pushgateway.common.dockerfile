# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

ARG PUSHGATEWAY_VERSION=v1.3.1

FROM golang:1.26.12 AS builder
ARG PUSHGATEWAY_VERSION
ARG TARGETOS
ARG TARGETARCH

WORKDIR /src
RUN git clone --depth 1 --branch "${PUSHGATEWAY_VERSION}" \
      https://github.com/prometheus/pushgateway.git . && \
    CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} \
      go build -mod=vendor -tags netgo -trimpath \
        -ldflags "-s -w -X github.com/prometheus/common/version.Version=${PUSHGATEWAY_VERSION#v} -X github.com/prometheus/common/version.Revision=$(git rev-parse HEAD)" \
        -o /out/pushgateway .

FROM prom/pushgateway:${PUSHGATEWAY_VERSION}
COPY --from=builder --chown=65534:65534 /out/pushgateway /bin/pushgateway
