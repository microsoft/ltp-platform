# Copyright (c) Microsoft Corporation
# All rights reserved.
#
# MIT License
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED *AS IS*, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
# BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
# DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

# Build Cilium-owned binaries from source with the official v1.20.4 builder,
# retaining its BPF/LLVM tools while selecting the patched Go toolchain.
# Rebuild the runtime's Go utilities with the same patch release.
#

ARG CILIUM_VERSION=v1.20.4
ARG PEBBLE_VERSION=v1.32.2
ARG CILIUM_BUILDER_IMAGE=quay.io/cilium/cilium-builder:66897bc214ae487c12578033551e0404996a88e7@sha256:3e560a0977aecc72f1dca43d0e8e101fbc5415e22a638dd61ebf29f44f43920f
ARG CILIUM_RUNTIME_IMAGE=quay.io/cilium/cilium-runtime:d3ef3d6b993da541b58cb69b832f432d8d753059@sha256:577a057256325f139db1acb598d73c0cf7cd081f4bcc8ecb942c271a8ca32dbd
ARG CILIUM_ENVOY_IMAGE=quay.io/cilium/cilium-envoy:v1.39.5-1792733054-8c73b2816bc8239e27f1fd53b271884688137459@sha256:547ab45f6092f681d9f54f3be9fa8fb1e705c9c5dc2df388efe3a52aa6965629

# Stage 1: Build Cilium with the builder and commands pinned by upstream v1.20.4.
FROM --platform=${BUILDPLATFORM} ${CILIUM_BUILDER_IMAGE} AS builder
ARG CILIUM_VERSION
ARG PEBBLE_VERSION
ARG TARGETOS
ARG TARGETARCH
ARG BUILDARCH
ENV GOTOOLCHAIN=go1.26.12

WORKDIR /workspace/cilium
RUN git clone --depth 1 --branch ${CILIUM_VERSION} \
    https://github.com/cilium/cilium.git .

RUN go get github.com/go-openapi/swag/jsonutils@v0.27.1 \
      github.com/go-openapi/swag/yamlutils@v0.27.1 && \
    go get github.com/gopacket/gopacket@v1.7.1 && \
    go get golang.org/x/net@v0.62.0 && \
    go get go.opentelemetry.io/otel/sdk@v1.47.0 \
      go.opentelemetry.io/otel/trace@v1.47.0 && \
    go mod tidy && \
    go mod vendor

# Build and install the same container targets as the upstream Cilium Dockerfile.
RUN make GOARCH=${TARGETARCH} \
    DESTDIR=/tmp/install/${TARGETOS}/${TARGETARCH} \
    PKG_BUILD=1 NOSTRIP=1 \
    build-container install-container-binary

# Match upstream release stripping after retaining symbols during compilation.
RUN set -xe && \
    cd /tmp/install/${TARGETOS}/${TARGETARCH} && \
    find . -type f -executable -exec sh -c \
      'objcopy_cmd=objcopy; \
       if [ "${TARGETARCH}" = "amd64" ]; then objcopy_cmd=x86_64-linux-gnu-objcopy; \
       elif [ "${TARGETARCH}" = "arm64" ]; then objcopy_cmd=aarch64-linux-gnu-objcopy; fi; \
       filename=$(basename "$0"); \
       "$objcopy_cmd" --only-keep-debug "$0" "$0.debug"; \
       "$objcopy_cmd" --strip-all "$0"; \
       (cd "$(dirname "$0")" && "$objcopy_cmd" --add-gnu-debuglink="${filename}.debug" "$filename"); \
       rm "$0.debug"' \
      {} \;

# Replace the runtime base's Pebble binary with a patched release.
RUN GOOS=${TARGETOS} GOARCH=${TARGETARCH} CGO_ENABLED=0 \
    GOBIN=/tmp/pebble-bin go install -trimpath -ldflags="-s -w" \
      github.com/canonical/pebble/cmd/pebble@${PEBBLE_VERSION} && \
    install -m 0755 /tmp/pebble-bin/pebble \
      /tmp/install/${TARGETOS}/${TARGETARCH}/usr/bin/pebble

# Generate licenses and bash completion
RUN make GOARCH=${BUILDARCH} \
      DESTDIR=/tmp/install/${TARGETOS}/${TARGETARCH} \
      PKG_BUILD=1 install-bash-completion licenses-all && \
    mv LICENSE.all /tmp/install/${TARGETOS}/${TARGETARCH}/LICENSE.all

RUN cp images/cilium/init-container.sh \
      plugins/cilium-cni/install-plugin.sh \
      plugins/cilium-cni/cni-uninstall.sh \
      /tmp/install/${TARGETOS}/${TARGETARCH}/

# Reuse the matching release's source versions and build flags for runtime tools.
FROM golang:1.26.12 AS runtime-go-builder
ARG TARGETARCH
ENV GOTOOLCHAIN=local
COPY --from=builder /workspace/cilium/images/runtime/ /src/
RUN /src/build-gops.sh && \
    /src/build-cni.sh && \
    /src/build-iptables-wrapper.sh

# Stage 2: Envoy binaries from official image
FROM ${CILIUM_ENVOY_IMAGE} AS cilium-envoy

# Stage 3: Runtime image (LLVM, BPF tools, iptables, gops, CNI already included)
FROM ${CILIUM_RUNTIME_IMAGE} AS release
ARG TARGETOS
ARG TARGETARCH

# Apply latest Ubuntu security updates (fixes libc6, libgnutls30t64, libsystemd0)
RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*
RUN echo ". /etc/profile.d/bash_completion.sh" >> /etc/bash.bashrc
COPY --from=cilium-envoy /usr/bin/cilium-envoy /usr/bin/cilium-envoy-starter /usr/bin/
ENV HUBBLE_SERVER=unix:///var/run/cilium/hubble.sock
COPY --from=builder /tmp/install/${TARGETOS}/${TARGETARCH} /
COPY --from=runtime-go-builder /out/ /
RUN /usr/bin/hubble completion bash > /etc/bash_completion.d/hubble
WORKDIR /home/cilium
ENV INITSYSTEM="SYSTEMD"
CMD ["/usr/bin/cilium-dbg"]
