# 后端服务镜像: Python 3.13 精简版
ARG PYTHON_BASE=python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ARG NATIVE_BUILD_BASE=python:3.11.18-slim-trixie@sha256:ffe4b0c76963e64f05484d74dbb3f67fad1effcf3c5c22c2235f0fafc8a9c98f
ARG DEBIAN_MIRROR=http://deb.debian.org

FROM debian:trixie-slim@sha256:38a76d01668772e381ad2826d876627c89e7133e2f8a0f5d567306798b0f2a16 AS sqlite-security
ENV SOURCE_DATE_EPOCH=1794873600 TZ=UTC LC_ALL=C
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential tcl8.6-dev pkg-config patch xz-utils \
    && test "$(gcc -dumpfullversion)" = 14.2.0
WORKDIR /src
ADD --checksum=sha256:faeff7682200b3dd58c8f0f229892a7271c73c1fdabc86e7315eb31eb7cb6e83 https://snapshot.debian.org/file/c49acf244fe87e12aa11698a792dd6090c1b4eb9 /inputs/source.tar.xz
ADD --checksum=sha256:ec8e9bb58db16bd661c6f44426855536831f3a004ac1aa8292d24db2ac504999 https://snapshot.debian.org/file/a9330165caaaf099235672346ba4a0069119eb64 /inputs/sqlite3_3.54.1-2.debian.tar.xz
COPY security/sqlite-backport/*.patch /inputs/
RUN tar -xf /inputs/source.tar.xz --strip-components=1 \
    && tar -xf /inputs/sqlite3_3.54.1-2.debian.tar.xz \
    && for p in $(grep '^[^#]' debian/patches/series); do patch --fuzz=0 -p1 < "debian/patches/$p" || exit 1; done \
    && echo '6ec1fd53c3412a1e28c474107201106ad176689953cb641cee7fa82ea00e943f  /inputs/recover-production.patch' | sha256sum -c - \
    && patch --fuzz=0 -p1 < /inputs/recover-production.patch \
    && echo '02c7d87dd48d7c3de4309d27a03ceec3657ff1de6519d82b4715d45ced92e9fc  /inputs/fts5-production.patch' | sha256sum -c - \
    && patch --fuzz=0 -p1 < /inputs/fts5-production.patch \
    && echo '4dc5df4ae341b7c39bb7d26d7748ddc09a43ccd6771d9268ace166d9046ca63b  ext/recover/sqlite3recover.c' | sha256sum -c - \
    && echo '06467de73577360e9d19684aa60d7ba091c3175eb71e3c2ede7ee4ea7db280c3  ext/fts5/fts5_main.c' | sha256sum -c - \
    && echo 'dcba6dd07d505d39cbbabe106b66cfc7633799dcd9dcc65e1ece5af741561fab  /inputs/fts5-december.patch' | sha256sum -c - \
    && patch --fuzz=0 -p1 < /inputs/fts5-december.patch \
    && printf '%s\n' \
         '6fa163273855ec322cec78c4664d0a7cdc4ba130508ca9adeb30d0cd61feb58d  ext/fts5/fts5Int.h' \
         '9179e2f6e9b2faf3466c072e9f83da0f68811a21e05fb0d503c4b617bf10eb75  ext/fts5/fts5_buffer.c' \
         'bfea69d3e838bb0784ba2b379c6a9c743fbfd0a6355fb2ecd4267a32db94a0d2  ext/fts5/fts5_config.c' \
         'daa359f6b9e37d65f747b05b6ee3d658268b996b81c2d1aed08c89867bba06f1  ext/fts5/fts5_expr.c' \
         'e4bc633ad6b07894487c33bcbf2695bf3b6faf77466f6cb59bb4109a25c6415f  ext/fts5/fts5_index.c' \
         '05a5b158961d68780cce2f3d151525e8aafdc4513302ef35e09f854ae5d2ff86  ext/fts5/fts5_main.c' \
       | sha256sum -c -
RUN sed '/^\s*dh_testdir$/d' debian/rules > /tmp/library.mk \
    && printf '\nshared: configure\n\t$(MAKE) -C debian/8.6 -j2 libsqlite3.so\n' >> /tmp/library.mk \
    && make -f /tmp/library.mk TCLV_SECONDARY= shared \
    && install -D -m 0644 debian/8.6/libsqlite3.so /out/usr/lib/x86_64-linux-gnu/libsqlite3.so.3.54.1 \
    && strip --strip-unneeded /out/usr/lib/x86_64-linux-gnu/libsqlite3.so.3.54.1 \
    && echo '9798308d1e2cf8e46454e11e4951f467ece00ec76b4ef80db6698bd3abbee0c4  /out/usr/lib/x86_64-linux-gnu/libsqlite3.so.3.54.1' | sha256sum -c -
ADD --checksum=sha256:7789bf0b2338b781de388d83d7c473f9386c9ef638af110b5c1b3d1debb36f00 https://snapshot.debian.org/file/a20ce6080f324fec313559502446a666b67599f4 /inputs/libsqlite3.deb
# Keep the signed-index package layout, SONAME and dependencies, and record the local revision.
RUN set -eu; \
    library=usr/lib/x86_64-linux-gnu/libsqlite3.so.3.54.1; \
    echo "9798308d1e2cf8e46454e11e4951f467ece00ec76b4ef80db6698bd3abbee0c4  /out/$library" | sha256sum -c -; \
    dpkg-deb -R /inputs/libsqlite3.deb /package; \
    cd /package; \
    md5sum -c DEBIAN/md5sums; \
    echo "225ceb839db2c1dd484cfcaa5ef9fbdd429eb1d5f1e0c39fbd50150bca5fc7bc  $library" | sha256sum -c -; \
    install -m 0644 "/out/$library" "$library"; \
    sed -i "s|^.*  $library$|$(md5sum "$library")|" DEBIAN/md5sums; \
    md5sum -c DEBIAN/md5sums; \
    sed -i -e 's/^Version: 3\.54\.1-2$/Version: 3.54.1-2+trip2/' \
        -e 's/^Maintainer: .*/Maintainer: Trip Planner downstream build <build@tripplanner.invalid>/' \
        -e "s/^Installed-Size: .*/Installed-Size: $(du -sk --apparent-size usr | cut -f1)/" DEBIAN/control; \
    mkdir -p /packages; \
    dpkg-deb --root-owner-group --build . /packages/libsqlite3-0.deb; \
    test "$(dpkg-deb -f /packages/libsqlite3-0.deb Version)" = '3.54.1-2+trip2'

FROM ${NATIVE_BUILD_BASE} AS native-base
ARG DEBIAN_MIRROR
RUN sed -i "s|http://deb.debian.org/|${DEBIAN_MIRROR}/|g" /etc/apt/sources.list.d/debian.sources \
    && mv /etc/apt/apt.conf.d/docker-clean /tmp/trip-apt-docker-clean

FROM ${PYTHON_BASE} AS python-base
ARG DEBIAN_MIRROR
RUN sed -i "s|http://deb.debian.org/|${DEBIAN_MIRROR}/|g" /etc/apt/sources.list.d/debian.sources \
    && mv /etc/apt/apt.conf.d/docker-clean /tmp/trip-apt-docker-clean

FROM scratch AS cpython-source

FROM native-base AS native-build-inputs
USER root
COPY security/native-backports/build-inputs.sh security/native-backports/sources.sha256 /patches/
# Keep this stage's verified indexes for libstdc++'s later exact-package download.
RUN --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    bash /patches/build-inputs.sh --dependencies-only
RUN --mount=type=cache,id=trip-native-sources,target=/native-source-cache \
    bash /patches/build-inputs.sh --sources-only /native-source-cache
FROM native-build-inputs AS glibc-compiled
COPY security/native-backports/build-glibc.sh security/native-backports/glibc-compatibility.sha256 /patches/
COPY security/native-backports/patches/glibc-14683[78].patch /patches/patches/
RUN bash /patches/build-glibc.sh

FROM native-build-inputs AS glibc-hardened-compiled
COPY security/native-backports/build-glibc.sh security/native-backports/glibc-compatibility.sha256 /patches/
COPY security/native-backports/patches/glibc-14683[78].patch /patches/patches/
COPY security/glibc-hardening/tls-guard.patch security/glibc-hardening/stack-randomization.patch security/glibc-hardening/arena-randomization.patch security/glibc-hardening/hardening-patches.sha256 /hardening/
RUN bash /patches/build-glibc.sh --hardening

FROM glibc-hardened-compiled AS glibc-backport
COPY security/native-backports/check-glibc.sh security/native-backports/glibc-tests.sha256 security/native-backports/glibc-boundary-regression.c /patches/
RUN bash /patches/check-glibc.sh
COPY security/glibc-hardening/ /hardening/
RUN bash /hardening/check-hardening.sh

FROM native-build-inputs AS libstdcxx-backport
COPY security/native-backports/build-libstdcxx.sh security/native-backports/libstdcxx-patches.sha256 /patches/
COPY security/native-backports/patches/gcc-*.patch /patches/patches/
RUN bash /patches/build-libstdcxx.sh

FROM native-build-inputs AS openssl-source-inputs
COPY security/openssl-backport/build-inputs.sh security/openssl-backport/sources.sha256 /openssl-patches/
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    bash /openssl-patches/build-inputs.sh

FROM openssl-source-inputs AS openssl-package-build
COPY security/openssl-backport/build.sh security/openssl-backport/patches.sha256 /openssl-patches/
COPY security/openssl-backport/patches/ /openssl-patches/patches/
RUN bash /openssl-patches/build.sh

FROM openssl-package-build AS openssl-backport-build
COPY security/openssl-backport/test-dgram-detect-peer.c /openssl-patches/
RUN cc -O2 -Wall -Wextra -Werror /openssl-patches/test-dgram-detect-peer.c -o /out/provenance/test-dgram-detect-peer -lcrypto

FROM python-base AS openssl-backport
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends binutils \
    libssl3t64=3.5.9-1~deb13u1 openssl=3.5.9-1~deb13u1 openssl-provider-legacy=3.5.9-1~deb13u1
COPY --from=openssl-package-build /out/packages/ /out/packages/
COPY --from=openssl-package-build /out/provenance/ /out/provenance/
COPY --from=openssl-backport-build /out/provenance/test-dgram-detect-peer /build/test-dgram-detect-peer
COPY security/openssl-backport/check-backport.sh /openssl-patches/
RUN bash /openssl-patches/check-backport.sh

FROM native-build-inputs AS util-linux-backport
COPY security/native-backports/build-util-linux.sh security/native-backports/util-linux-patches.txt security/native-backports/util-linux-patches.sha256 security/native-backports/openat2-regression.c security/native-backports/login-pam-rhost-regression.c security/native-backports/check-login-pam-rhost.py /patches/
COPY security/native-backports/patches/util-*.patch /patches/patches/
RUN bash /patches/build-util-linux.sh

FROM native-base AS pam-backport
COPY security/pam-backport/build-inputs.sh security/pam-backport/sources.sha256 /pam-patches/
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    bash /pam-patches/build-inputs.sh
COPY security/pam-backport /pam-patches
RUN bash /pam-patches/build.sh

FROM native-base AS dash-backport
COPY security/dash-backport/build-inputs.sh security/dash-backport/sources.sha256 /dash-patches/
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    bash /dash-patches/build-inputs.sh
COPY security/dash-backport /dash-patches
RUN bash /dash-patches/build.sh

FROM python-base AS cpython-backport
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends dpkg-dev gcc libc6-dev make patch xz-utils curl
# An optional local archive covers proxies that repeatedly truncate upstream downloads.
RUN --mount=type=bind,from=cpython-source,target=/source \
    if [ -f /source/Python-3.13.18.tar.xz ]; then \
      cp /source/Python-3.13.18.tar.xz /tmp/Python-3.13.18.tar.xz; \
    else \
      for attempt in 1 2 3; do \
        curl --fail --location --connect-timeout 20 --max-time 180 --continue-at - \
          --output /tmp/Python-3.13.18.tar.xz https://www.python.org/ftp/python/3.13.18/Python-3.13.18.tar.xz && break; \
        test "$attempt" -lt 3 || exit 1; \
      done; \
    fi \
    && echo 'abb0102e6d4ae027509bcb82327d9dd85515b44a3ba8ad538cfc5e9847029f68  /tmp/Python-3.13.18.tar.xz' | sha256sum -c -
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends libbluetooth-dev
COPY security/cpython-backports/*.patch \
    security/cpython-backports/patches.sha256 \
    security/cpython-backports/README.md \
    security/cpython-backports/build.sh /patches/
RUN sh /patches/build.sh debian
COPY security/cpython-backports/test.sh /patches/
RUN sh /patches/test.sh

FROM python-base AS python-dependencies
COPY --from=cpython-backport /out/libpython3.13.so.1.0 /usr/local/lib/libpython3.13.so.1.0
COPY --from=cpython-backport /out/lib-dynload/ /usr/local/lib/python3.13/lib-dynload/
COPY --from=cpython-backport /out/http/ /usr/local/lib/python3.13/http/
COPY --from=cpython-backport /out/stdlib/ /usr/local/lib/python3.13/
COPY --from=cpython-backport /out/provenance/ /usr/local/share/tripplanner/cpython-backports/
WORKDIR /app
COPY requirements.txt requirements-lock.txt requirements-no-orjson.txt install_requirements.py ./
# Keep locked wheel installation independent of native source rebuilds.
RUN --mount=type=cache,target=/root/.cache/pip \
    for attempt in 1 2 3; do \
      pip install --retries 5 --timeout 120 --upgrade pip==26.2.2 setuptools==84.2.1 \
        && python install_requirements.py --retries 5 --timeout 120 && exit 0; \
      if [ "$attempt" -lt 3 ]; then sleep 2; fi; \
    done; exit 1

FROM python-dependencies AS runtime-security-base
USER root
COPY --from=openssl-backport /out/packages/ /tmp/openssl-backports/
# Keep the reviewed OpenSSL packages during the general upgrade while the
# distribution release still lacks the DTLS and Base64 backports.
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update \
    && apt-get install -y --no-install-recommends --no-remove /tmp/openssl-backports/*.deb \
    && apt-mark hold libssl3t64 openssl openssl-provider-legacy \
    && apt-get upgrade -y \
    && apt-mark unhold libssl3t64 openssl openssl-provider-legacy \
    && rm -rf /tmp/openssl-backports
COPY runtime-security-packages.json /tmp/runtime-security-packages.json
COPY scripts/install_runtime_security_patches.py /tmp/install_runtime_security_patches.py
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    TRIP_SECURITY_IMAGE_BUILD=1 python /tmp/install_runtime_security_patches.py --lock /tmp/runtime-security-packages.json \
    && rm -f /usr/bin/infocmp && test ! -e /usr/bin/infocmp \
    && mv /tmp/trip-apt-docker-clean /etc/apt/apt.conf.d/docker-clean

FROM runtime-security-base
COPY --from=glibc-backport /out/ /tmp/native-backports/
COPY --from=libstdcxx-backport /out/ /tmp/native-backports/
COPY --from=util-linux-backport /out/ /tmp/native-backports/
COPY --from=pam-backport /out/packages/ /tmp/native-backports/
COPY --from=dash-backport /out/packages/ /tmp/native-backports/
COPY --from=sqlite-security /packages/ /tmp/native-backports/
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove /tmp/native-backports/*.deb \
    && rm -rf /tmp/native-backports
COPY --from=pam-backport /out/provenance/ /usr/local/share/tripplanner/pam-backport/
COPY --from=dash-backport /out/provenance/ /usr/local/share/tripplanner/dash-backport/
COPY --from=openssl-backport /out/provenance/ /usr/local/share/tripplanner/openssl-backport/
COPY --from=glibc-backport /hardening-proof/ /usr/local/share/tripplanner/glibc-hardening/
# 2. 复制应用代码
COPY app ./app
COPY evals ./evals
COPY run.py .
COPY scripts ./scripts
# 手工维护的旅游知识随镜像发布；运行数据通过 Compose 绑定到宿主机持久化。
COPY data/knowledge ./data/knowledge

# 3. 非 root 用户运行；显式挂载的数据目录仍可按授权权限读写。
RUN (id -u appuser >/dev/null 2>&1 || useradd -m -K SUB_UID_COUNT=0 -K SUB_GID_COUNT=0 appuser) \
    && mkdir -p logs data/chroma runtime \
    && chown -R appuser:appuser /app
# Apply after the final ownership setup; retain runtime libraries and inventory
# tooling, and record actual removed binaries/aliases without erasing metadata.
# No Perl consumer remains after useradd. Keep dpkg metadata for the final scanner.
RUN path=/usr/lib/x86_64-linux-gnu/perl-base/File/Path.pm \
    && echo "5ed8eb2a8f5f1c3d40caec1f3104174880f8c653f87daa9927facaaa8e0cc9e5  $path" | sha256sum -c - \
    && rm "$path" && test ! -e "$path" \
    && TRIP_SECURITY_IMAGE_BUILD=1 python scripts/restrict_runtime_tools.py --apply \
    --manifest /usr/local/share/tripplanner/restricted-runtime-tools.json
USER appuser

# Clear RES_NOAAAA even when the container inherits "options no-aaaa" (CVE-2026-148716).
ENV RES_OPTIONS=-no-aaaa
EXPOSE 9000

# Release metadata must not invalidate the locked dependency installation layer.
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.source="https://github.com/WangJinyangX/langchain-trip-planner"

# Internal capabilities only. Java/Flyway owns business tables and task scheduling.
CMD ["uvicorn", "app.agent_api.main:app", "--host", "0.0.0.0", "--port", "9000", "--workers", "1"]
