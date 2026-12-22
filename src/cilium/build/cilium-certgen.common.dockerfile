# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

ARG GOLANG_VERSION=1.27.5
ARG CERTGEN_VERSION=v0.4.13

FROM golang:${GOLANG_VERSION}-alpine3.24 AS builder
ARG CERTGEN_VERSION
ENV GOTOOLCHAIN=local CGO_ENABLED=0
WORKDIR /src
RUN wget -O /tmp/certgen.tar.gz "https://codeload.github.com/cilium/certgen/tar.gz/refs/tags/${CERTGEN_VERSION}" && \
    tar -xzf /tmp/certgen.tar.gz --strip-components=1

# Refresh the release's vendored sources before compiling.
RUN go get golang.org/x/net@v0.64.0 && go mod vendor && \
    go build -mod=vendor -trimpath -ldflags="-s -w" -o /out/cilium-certgen . && \
    go version -m /out/cilium-certgen | grep -F 'golang.org/x/net' | grep -w 'v0.64.0'
RUN mkdir -p /out/licenses && cp LICENSE /out/licenses/certgen && \
    cp /usr/local/go/LICENSE /out/licenses/go && \
    find vendor -type f \( -iname 'license*' -o -iname 'notice*' -o -iname 'copying*' \) \
    -exec sh -ec 'mkdir -p "/out/licenses/$(dirname "$1")"; cp "$1" "/out/licenses/$1"' sh {} \;

FROM scratch
COPY --from=builder /out/licenses /licenses
COPY --from=builder /out/cilium-certgen /usr/bin/cilium-certgen
USER 65532:65532
ENTRYPOINT ["/usr/bin/cilium-certgen"]
