FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS openssl-security
RUN apk upgrade --no-cache && apk add --no-cache alpine-sdk linux-headers perl
COPY --from=trip-alpine /openssl-backport /trip-openssl
RUN --mount=type=cache,id=trip-alpine-openssl-source,target=/sources,sharing=locked \
    sh /trip-openssl/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS busybox-security
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk linux-headers openssl-dev utmps-dev utmps-static perl zip
COPY --from=trip-alpine /busybox-backport /trip-busybox
RUN sh /trip-busybox/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS curl-maintenance
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk git curl gnupg brotli-dev c-ares-dev libidn2-dev libpsl-dev \
       nghttp2-dev openssl-dev zlib-dev zstd-dev nghttp2 python3 groff perl
COPY --from=trip-alpine /curl-maintenance /trip-curl
RUN --mount=type=cache,id=trip-alpine-curl-maintenance-source,target=/sources,sharing=locked \
    sh /trip-curl/fetch-and-verify.sh --download
RUN --network=none --mount=type=cache,id=trip-alpine-curl-maintenance-source,target=/sources,sharing=locked \
    sh /trip-curl/build.sh

# Use the existing Alpine archive tools to unpack only npm CLI inputs, never app dependencies.
FROM busybox-security AS npm-maintenance
ADD --checksum=sha256:dd50f9425eb1d614f1cc8f6772b7ff6b2aa71213651d82b23b5878a90af8de0a https://deb.debian.org/debian/pool/main/n/node-tar/node-tar_7.5.24+~4.0.1-2_all.deb /packages/node-tar.deb
ADD --checksum=sha256:2496cc925f2b0e50b74b565ba97add36146ee3cf995c3e602f2a9e5a4333c0ba https://registry.npmjs.org/glob/-/glob-14.0.9.tgz /packages/glob.tgz
ADD --checksum=sha256:d40cebf4cdc8685dc7d4dad80e9da37e37d40a182d23232a9468062a46304258 https://registry.npmjs.org/minimatch/-/minimatch-11.0.10.tgz /packages/minimatch.tgz
ADD --checksum=sha256:d8eab172188bcaa83b950160fcd7c0b9dc68f44f7c470660e5d7f4c8a437d658 https://registry.npmjs.org/@isaacs/nonrecursive-glob-match/-/nonrecursive-glob-match-1.1.0.tgz /packages/nonrecursive-glob-match.tgz
ADD --checksum=sha256:28d5862f70595973f00d63bb219083d6ed7a28488685a73a1c3340ba55688675 https://registry.npmjs.org/path-scurry/-/path-scurry-3.0.0.tgz /packages/path-scurry.tgz
ADD --checksum=sha256:4c4f8cd6dcf08fce4cbf1b1514aebbc5036da6b2aa1f4b7674a6ad62b8584956 https://registry.npmjs.org/postcss-selector-parser/-/postcss-selector-parser-7.2.1.tgz /packages/postcss-selector-parser.tgz
WORKDIR /packages
RUN --network=none set -eu; \
    ar x node-tar.deb data.tar.xz; unxz data.tar.xz; \
    tar xf data.tar ./usr/share/nodejs/tar ./usr/share/doc/node-tar; \
    mkdir /updates; mv usr/share/nodejs/tar /updates/tar; mv usr/share/doc/node-tar /updates/tar/debian; \
    for name in glob minimatch @isaacs/nonrecursive-glob-match path-scurry postcss-selector-parser; do \
      mkdir -p "/updates/$name"; \
      tar -xzf "${name##*/}.tgz" --strip-components=1 -C "/updates/$name"; \
    done
ADD --checksum=sha256:fa0711dd513fa1386bbad3962a292cb813461cb57dedf07d6eb7efe76dffe897 https://registry.npmjs.org/npm/-/npm-12.2.3.tgz /updates/npm.tgz

# Keep Vite's locked esbuild API, but compile the CLI with the maintained Go toolchain.
FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS esbuild-security
RUN apk upgrade --no-cache
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
WORKDIR /src
COPY build/esbuild.go.mod go.mod
COPY build/esbuild.go.sum go.sum
RUN cp go.sum /tmp/locked && go mod download && cmp go.sum /tmp/locked && go mod verify
RUN --network=none go build -p 2 -mod=readonly -trimpath -ldflags="-s -w" \
    -o /out/esbuild github.com/evanw/esbuild/cmd/esbuild \
    && go version -m /out/esbuild > /out/esbuild.buildinfo

FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS build
RUN apk upgrade --no-cache
RUN --network=none --mount=type=bind,from=npm-maintenance,source=/updates,target=/updates \
    --mount=type=bind,source=build/prepare-npm.cjs,target=/prepare-npm.cjs \
    rm -rf /usr/local/lib/node_modules/npm \
    && mkdir /usr/local/lib/node_modules/npm \
    && cd /usr/local/lib/node_modules/npm \
    && tar -xzf /updates/npm.tgz --strip-components=1 \
    && node /prepare-npm.cjs && npm --version

WORKDIR /app
COPY --from=esbuild-security /out/esbuild /usr/local/bin/esbuild
ENV ESBUILD_BINARY_PATH=/usr/local/bin/esbuild
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    for attempt in 1 2 3; do \
      if npm ci --fetch-retries=5 --fetch-retry-mintimeout=10000; then \
        test "$(esbuild --version)" = "$(node -p "require('esbuild/package.json').version")" \
          && cp "$ESBUILD_BINARY_PATH" "node_modules/@esbuild/linux-$(node -p process.arch)/bin/esbuild" \
          && node -e "require('esbuild').transformSync('let a = 1')" && exit 0; \
        exit 1; \
      fi; \
      if [ "$attempt" -lt 3 ]; then sleep 2; fi; \
    done; exit 1

COPY . .
# 前端 .env 的地图 Key 属于浏览器公开配置；Docker 演示强制同源 API，
# 不使用开发环境的 VITE_API_BASE_URL 直连后端端口。
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build

FROM nginx:1.30.9-alpine@sha256:f4d899d80aace5e118306956588eb256be0a1bcac97058d98e4788cd1c9082d5
# Upstream Nginx tags can predate signed Alpine security package updates.
RUN apk upgrade --no-cache
COPY --from=busybox-security /out/ /tmp/trip-busybox/
RUN sh /tmp/trip-busybox/install.sh && rm -rf /tmp/trip-busybox
RUN --mount=type=bind,from=openssl-security,source=/out,target=/tmp/trip-openssl \
    sh /tmp/trip-openssl/install.sh
RUN --mount=type=bind,from=curl-maintenance,source=/out,target=/tmp/trip-curl \
    sh /tmp/trip-curl/install.sh
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY nginx.conf /etc/nginx/trip-common.conf
RUN sed -i 's/X-Forwarded-Proto $scheme;/X-Forwarded-Proto $trip_request_scheme;/g' /etc/nginx/trip-common.conf
COPY nginx-public.conf.template /etc/nginx/templates/default.conf.template
ENV TRUSTED_PROXY_CIDR=127.0.0.1/32 \
    NGINX_ENVSUBST_FILTER=TRUSTED_PROXY_CIDR
COPY --from=build /app/dist /usr/share/nginx/html
COPY --chmod=755 40-trip-runtime-config.sh /docker-entrypoint.d/40-trip-runtime-config.sh

EXPOSE 80
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.source="https://github.com/WangJinyangX/langchain-trip-planner"
