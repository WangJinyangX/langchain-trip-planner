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

FROM node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS build
RUN apk upgrade --no-cache

WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm \
    for attempt in 1 2 3; do \
      npm ci --fetch-retries=5 --fetch-retry-mintimeout=10000 && exit 0; \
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
