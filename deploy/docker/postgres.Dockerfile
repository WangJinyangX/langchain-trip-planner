# Preserve the official PostgreSQL17 server and entrypoint, refreshing signed OS fixes.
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

FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS gosu-security
RUN apk upgrade --no-cache
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org
WORKDIR /src
ADD --checksum=sha256:2b70da8a5480fafedc16bb1fc91b572f064d03df736cbd91a616af2f1b66ab51 https://codeload.github.com/tianon/gosu/tar.gz/29b939aa5bd4dc588af765b8248f6e39150d2565 /tmp/gosu-source.tar.gz
RUN tar -xzf /tmp/gosu-source.tar.gz --strip-components=1 -C /src
COPY gosu.go.mod ./go.mod
COPY gosu.go.sum ./go.sum
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build \
    go mod download && go mod verify \
    && go build -mod=readonly -trimpath -ldflags='-s -w' -o /out/gosu . \
    && go version -m /out/gosu > /out/gosu.buildinfo \
    && grep -Eq 'github\.com/moby/sys/user[[:space:]]v0\.4\.1[[:space:]]' /out/gosu.buildinfo \
    && grep -Eq 'golang\.org/x/sys[[:space:]]v0\.50\.0[[:space:]]' /out/gosu.buildinfo

# An optional named context supplies the signed Alpine main repository for large compiler packages.
FROM scratch AS pgvector-apk

FROM postgres:17.12-alpine@sha256:526f86d93c6ea08fd3f1fe5605650cacc781b2c6013169a0ad8f42c7d3d84f32 AS pgvector-build
RUN apk upgrade --no-cache
# Build against the exact official PostgreSQL server headers and PGXS.
# Do not mix Alpine's independently packaged PostgreSQL server binaries.
# The pinned server's actual build config is LLVM21/clang-21, not LLVM22.
RUN --mount=type=bind,from=pgvector-apk,target=/pg-apk set -eu; \
    test "$(printf '%s' "$DOCKER_PG_LLVM_DEPS" | xargs)" = "llvm21-dev clang21"; \
    set --; \
    if [ -d /pg-apk/x86_64 ]; then \
      set -- --no-network --repositories-file /dev/null --repository /pg-apk; \
    fi; \
    apk "$@" add --no-cache build-base linux-headers llvm21 clang21; \
    test "$(pg_config --version)" = "PostgreSQL 17.12"; \
    test -f "$(pg_config --includedir-server)/postgres.h"; \
    test -f "$(pg_config --pgxs)"; \
    global="$(dirname "$(pg_config --pgxs)")/../Makefile.global"; \
    grep -Ex 'with_llvm[[:space:]]*=[[:space:]]*yes[[:space:]]*' "$global"; \
    grep -Ex 'LLVM_BINPATH[[:space:]]*=[[:space:]]*/usr/lib/llvm21/bin[[:space:]]*' "$global"; \
    grep -Ex 'CLANG[[:space:]]*=[[:space:]]*(clang-21|/usr/bin/clang-21|/usr/lib/llvm21/bin/clang-21)[[:space:]]*' "$global"; \
    clang-21 --version | grep -E 'clang version 21\.'; \
    /usr/lib/llvm21/bin/llvm-lto --version | grep -E 'LLVM version 21\.[0-9]+\.[0-9]+'
WORKDIR /src/pgvector
ADD --checksum=sha256:da29e434fa3eca443878bd6f7995b1ed9479130185a83d5e8dd7214e940dc247 https://codeload.github.com/pgvector/pgvector/tar.gz/5ffa949c3f286ec8fe3b37ec4c17dd24d2522afc /tmp/pgvector-source.tar.gz
RUN tar -xzf /tmp/pgvector-source.tar.gz --strip-components=1 \
    && echo '6bba9ebeb73e27477463b05e5ef1bf303bccbddb3db9bbc95905d351604d6a87  LICENSE' | sha256sum -c - \
    && grep -Fx "default_version = '1.0.0'" vector.control \
    && make -j2 PG_CONFIG=/usr/local/bin/pg_config OPTFLAGS="" \
    && make PG_CONFIG=/usr/local/bin/pg_config OPTFLAGS="" DESTDIR=/out install \
    && install -D -m 0644 LICENSE /out/usr/local/share/doc/pgvector/LICENSE \
    && install -D -m 0644 README.md /out/usr/local/share/doc/pgvector/README.md \
    && test -f "/out$(pg_config --pkglibdir)/vector.so" \
    && test -f "/out$(pg_config --sharedir)/extension/vector.control"

FROM postgres:17.12-alpine@sha256:526f86d93c6ea08fd3f1fe5605650cacc781b2c6013169a0ad8f42c7d3d84f32
RUN apk upgrade --no-cache && apk add --no-cache 'zlib>=1.4-r0'
COPY --from=busybox-security /out/ /tmp/trip-busybox/
RUN sh /tmp/trip-busybox/install.sh && rm -rf /tmp/trip-busybox
RUN --mount=type=bind,from=openssl-security,source=/out,target=/tmp/trip-openssl \
    sh /tmp/trip-openssl/install.sh
COPY --from=gosu-security /out/gosu /usr/local/bin/gosu
COPY --from=gosu-security /out/gosu.buildinfo /usr/local/share/tripplanner/gosu/gosu.buildinfo
COPY --from=gosu-security /src/LICENSE /usr/local/share/tripplanner/gosu/LICENSE
ENV GOSU_VERSION=1.20
RUN gosu --version && gosu nobody id
COPY --from=pgvector-build /out/usr/local/ /usr/local/
RUN test "$(pg_config --version)" = "PostgreSQL 17.12" \
    && test -f "$(pg_config --pkglibdir)/vector.so" \
    && grep -Fx "default_version = '1.0.0'" "$(pg_config --sharedir)/extension/vector.control"
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.source="https://github.com/WangJinyangX/langchain-trip-planner"
