# Official Caddy source and standard modules, with upstream security dependencies.
FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS openssl-security
RUN apk upgrade --no-cache && apk add --no-cache alpine-sdk linux-headers perl
COPY openssl-backport /trip-openssl
RUN --mount=type=cache,id=trip-alpine-openssl-source,target=/sources,sharing=locked \
    sh /trip-openssl/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS busybox-security
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk linux-headers openssl-dev utmps-dev utmps-static perl zip
COPY busybox-backport /trip-busybox
RUN sh /trip-busybox/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS curl-maintenance
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk git curl gnupg brotli-dev c-ares-dev libidn2-dev libpsl-dev \
       nghttp2-dev openssl-dev zlib-dev zstd-dev nghttp2 python3 groff perl
COPY curl-maintenance /trip-curl
RUN --mount=type=cache,id=trip-alpine-curl-maintenance-source,target=/sources,sharing=locked \
    sh /trip-curl/fetch-and-verify.sh --download
RUN --network=none --mount=type=cache,id=trip-alpine-curl-maintenance-source,target=/sources,sharing=locked \
    sh /trip-curl/build.sh


FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
RUN apk upgrade --no-cache
# The local build proxy truncates Go HTTP/2 downloads; this affects build fetches only.
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org GODEBUG=http2client=0
WORKDIR /src
ADD --checksum=sha256:7b8de20699ec38a43c97d70dd5347ed8e19d3db96d0c9d76ded020f018cb6e5e https://codeload.github.com/caddyserver/caddy/tar.gz/0d98caea58f794f88e709b1bef2880996a471bca /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 -C /src
# crypto v0.92.0 and certificates' upstream cddde30af36e migration remove
# go-jose/v3 from the linked PKI dependency chain;
# x/net and the builder include the fixes for GO-2026-7051 and GO-2026-7052.
COPY caddy.go.mod ./go.mod
COPY caddy.go.sum ./go.sum
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    for attempt in 1 2 3; do \
      go mod download && break; \
      if [ "$attempt" -eq 3 ]; then exit 1; fi; sleep 2; \
    done \
    && go mod verify \
    && go build -p 2 -mod=readonly -trimpath -ldflags="-s -w -X github.com/caddyserver/caddy/v2.CustomVersion=v2.11.9-security3" -o /out/caddy ./cmd/caddy \
    && go version -m /out/caddy > /out/buildinfo.txt \
    && ! grep -q 'github.com/go-jose/go-jose/v3' /out/buildinfo.txt \
    && grep -q 'golang.org/x/net[[:space:]]v0.64.0' /out/buildinfo.txt \
    && grep -q 'go.step.sm/crypto[[:space:]]v0.92.0' /out/buildinfo.txt \
    && grep -q 'go.opentelemetry.io/otel/sdk/log[[:space:]]v1.48.0' /out/buildinfo.txt \
    && grep -q 'go.opentelemetry.io/otel/exporters/otlp/otlplog/otlploghttp[[:space:]]v0.24.0' /out/buildinfo.txt \
    && grep -q 'go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetrichttp[[:space:]]v1.48.0' /out/buildinfo.txt \
    && grep -q 'go.opentelemetry.io/otel/exporters/otlp/otlptrace[[:space:]]v1.48.0' /out/buildinfo.txt
# Preserve upstream entrypoint, ACME support, trust roots and persistent directories.
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
RUN apk upgrade --no-cache
COPY --from=busybox-security /out/ /tmp/trip-busybox/
RUN sh /tmp/trip-busybox/install.sh && rm -rf /tmp/trip-busybox
RUN --mount=type=bind,from=openssl-security,source=/out,target=/tmp/trip-openssl \
    sh /tmp/trip-openssl/install.sh
RUN --mount=type=bind,from=curl-maintenance,source=/out,target=/tmp/trip-curl \
    sh /tmp/trip-curl/install.sh
COPY --from=build /out/caddy /usr/bin/caddy
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.source="https://github.com/WangJinyangX/langchain-trip-planner" \
      io.tripplanner.upstream="caddy-v2.11.9-security3"
