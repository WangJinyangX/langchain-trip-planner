# 后端服务镜像: Python 3.13 精简版
ARG PYTHON_BASE=python:3.13.18-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
ARG NATIVE_BUILD_BASE=debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
ARG DEBIAN_MIRROR=http://deb.debian.org

FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS sqlite-security
ENV SOURCE_DATE_EPOCH=1794873600 TZ=UTC LC_ALL=C
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential tcl8.6-dev pkg-config patch xz-utils \
    && test "$(gcc -dumpfullversion)" = 14.2.0
WORKDIR /src
ADD --checksum=sha256:6d39ea6d031ff37fbc48a1bd3e589f046b745700db0b806b4cf04f2231179f00 https://snapshot.debian.org/file/388993319559627352c5ff1b6c8f9e47f5ba45da /inputs/source.tar.xz
ADD --checksum=sha256:3e2dcb4472f49f0407e93cbfe2854972e5f8d261ac1923dfec18024388542e93 https://snapshot.debian.org/file/dad3c90e291fc174de9cad019d2b64df5e6fef0b /inputs/sqlite3_3.55.0-1.debian.tar.xz
COPY security/sqlite-backport/*.patch /inputs/
RUN tar -xf /inputs/source.tar.xz --strip-components=1 \
    && tar -xf /inputs/sqlite3_3.55.0-1.debian.tar.xz \
    && for p in $(grep '^[^#]' debian/patches/series); do patch --fuzz=0 -p1 < "debian/patches/$p" || exit 1; done \
    && echo '63e1d4cca7290a337e3f4c8c8068d46ec1a29e71c8a552f814c24d0f855de6f8  ext/recover/sqlite3recover.c' | sha256sum -c - \
    && echo '02c7d87dd48d7c3de4309d27a03ceec3657ff1de6519d82b4715d45ced92e9fc  /inputs/fts5-production.patch' | sha256sum -c - \
    && patch --fuzz=0 -p1 < /inputs/fts5-production.patch \
    && echo '98cfeeddc163aa70810e03887405c78a72337cc800a3b8828145d9309503259d  ext/fts5/fts5_main.c' | sha256sum -c - \
    && echo '7628c0dc1a1d23d327ee2ad18ad75dc5a3a7782d20866b941ba5f7961b084692  /inputs/fts5-december.patch' | sha256sum -c - \
    && patch --fuzz=0 -p1 < /inputs/fts5-december.patch \
    && printf '%s\n' \
         'feec7cac35969e1614c154f71865b5206efe804c9932aa573240e16a495bd21c  ext/fts5/fts5Int.h' \
         '9179e2f6e9b2faf3466c072e9f83da0f68811a21e05fb0d503c4b617bf10eb75  ext/fts5/fts5_buffer.c' \
         '5af01ac83d1eccb04bab4713b7fbdcaebf1349f50245e9b632051defc6dcb049  ext/fts5/fts5_config.c' \
         'e73efb77ceedeecb251067e643e78bafd974f9f7e3045e2887e0061d1030cf26  ext/fts5/fts5_expr.c' \
         '47ddfb98f4af7e8a0bd663ba202f6a1e50037813c0739e50448f87dcf9f4880f  ext/fts5/fts5_index.c' \
         '1c0eb84f5de4b2d54b5706d62d6f95713a6bbff8e9d8e145c52356a255fa53cf  ext/fts5/fts5_main.c' \
         '27cca498a3e5664cec1c98540fab924be955b44fd329b95c1a623ed8adbbc211  ext/fts5/fts5_storage.c' \
       | sha256sum -c - \
    && echo 'd249401d1f1b20b32c8b0f8d69b53ceff3ff2f9c108b456c6ffc323ef0cdb823  /inputs/fts5-sync.patch' | sha256sum -c - \
    && patch --fuzz=0 -p1 < /inputs/fts5-sync.patch \
    && printf '%s\n' \
         'd024f2279830003f90c823ec782ad4f058739fd36438b03b4506e5f385bc1d78  ext/fts5/fts5Int.h' \
         '01fd67cf056368faa65b824c3ccafbde817709059758ac886f90e47f622b0aa2  ext/fts5/fts5_index.c' \
         '493867a247b4a4d9b11b692deb5983ff6937f939803b33e18abe437b8a481a63  ext/fts5/fts5_storage.c' \
         '66c7a28f3bb60fa9cdf45f909b2be690d375b92ef2173beba58d337fa1a3e615  ext/fts5/fts5_main.c' \
       | sha256sum -c - \
    && echo '86c3841878126cfa504d2c620b8690148c18be28c568c6535e6dbad5e8e93779  /inputs/december-31.patch' | sha256sum -c - \
    && patch --fuzz=0 --batch -p1 < /inputs/december-31.patch \
    && printf '%s\n' \
         'e30dd7152e7315250d39796212b076ee80fa41f37cc37ab091243874aa642495  ext/fts3/fts3_write.c' \
         '53522694d3bf07d42ad1f744833bf5c2ddce73dc8d2b87be08b7ca4ef5efa899  ext/fts5/fts5Int.h' \
         '7a0df83fa717c7ac952b796eb13a2886130491548df677780407a4e3b7776c2d  ext/fts5/fts5_main.c' \
         '982545d56c222963e5de15513868d7ba7c12d746c90d2a8663470c663ba43b27  ext/fts5/fts5_vocab.c' \
         '66e11a8cd8de8a4a5244a77b212c4436eabcd64307dfe78dd835751a2f455cfd  ext/rtree/rtree.c' \
         'f6923b8a8d3ca5b4af0bf3383e41abd15fbd2663777edc7ef69456e13e95ff49  src/delete.c' \
         'fbf9ab47fdce404f2a5240b4d2b83fef93d18084578cb0f796027095b2e9c1f1  src/expr.c' \
         'b40c7b1757466bff9b3c188c2f70ff3c779b1fbe7df157be9031f0f3bb6fc418  src/json.c' \
       | sha256sum -c -
RUN sed '/^\s*dh_testdir$/d' debian/rules > /tmp/library.mk \
    && printf '\nshared: configure\n\t$(MAKE) -C debian/8.6 -j2 libsqlite3.so\n' >> /tmp/library.mk \
    && make -f /tmp/library.mk TCLV_SECONDARY= shared \
    && install -D -m 0644 debian/8.6/libsqlite3.so /out/usr/lib/x86_64-linux-gnu/libsqlite3.so.3.55.0 \
    && strip --strip-unneeded /out/usr/lib/x86_64-linux-gnu/libsqlite3.so.3.55.0 \
    && echo '364c289b52e48ec25d52d49561585e38f65cfbf6671e0d57b6d1551722b2ef5b  /out/usr/lib/x86_64-linux-gnu/libsqlite3.so.3.55.0' | sha256sum -c -
ADD --checksum=sha256:ffc824ffcf0031d997987da0fcca9991bf0e58b650e96f7f1625bef18d1ebfb0 https://snapshot.debian.org/file/3497aa47974951a3d9385beb9bd7f4559a13a4f5 /inputs/libsqlite3.deb
# Keep the signed-index package layout, SONAME and dependencies, and record the local revision.
RUN set -eu; \
    library=usr/lib/x86_64-linux-gnu/libsqlite3.so.3.55.0; \
    echo "364c289b52e48ec25d52d49561585e38f65cfbf6671e0d57b6d1551722b2ef5b  /out/$library" | sha256sum -c -; \
    dpkg-deb -R /inputs/libsqlite3.deb /package; \
    cd /package; \
    md5sum -c DEBIAN/md5sums; \
    echo "83dc2d9ee954b96caa94f2c4d7acb4d2bb8313015d92c6f7e879b7d69b676ea5  $library" | sha256sum -c -; \
    install -m 0644 "/out/$library" "$library"; \
    sed -i "s|^.*  $library$|$(md5sum "$library")|" DEBIAN/md5sums; \
    md5sum -c DEBIAN/md5sums; \
    sed -i -e 's/^Version: 3\.55\.0-1$/Version: 3.55.0-1+trip3/' \
        -e 's/^Maintainer: .*/Maintainer: Trip Planner downstream build <build@tripplanner.invalid>/' \
        -e "s/^Installed-Size: .*/Installed-Size: $(du -sk --apparent-size usr | cut -f1)/" DEBIAN/control; \
    mkdir -p /packages; \
    dpkg-deb --root-owner-group --build . /packages/libsqlite3-0.deb; \
    test "$(dpkg-deb -f /packages/libsqlite3-0.deb Version)" = '3.55.0-1+trip3'

FROM ${NATIVE_BUILD_BASE} AS native-base
ARG DEBIAN_MIRROR
RUN sed -i "s|http://deb.debian.org/|${DEBIAN_MIRROR}/|g" /etc/apt/sources.list.d/debian.sources \
    && mv /etc/apt/apt.conf.d/docker-clean /tmp/trip-apt-docker-clean
# Use the same interpreter as Debian's native build dependencies.
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends ca-certificates python3 \
    && test "$(command -v python3)" = /usr/bin/python3 \
    && test -z "$(command -v pip pip3 wheel)" \
    && python3 -c "import importlib.util as u; assert all(u.find_spec(p) is None for p in ('wheel', 'setuptools', 'pip', 'ensurepip'))"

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
    --mount=type=cache,id=trip-agent-openssl-sources,target=/openssl-sources,sharing=locked \
    bash /openssl-patches/build-inputs.sh

FROM openssl-source-inputs AS openssl-package-build
COPY security/openssl-backport/build.sh security/openssl-backport/patches.sha256 /openssl-patches/
COPY security/openssl-backport/patches/ /openssl-patches/patches/
RUN bash /openssl-patches/build.sh

FROM openssl-package-build AS openssl-backport-build
COPY security/openssl-backport/test-dgram-detect-peer.c /openssl-patches/
# Build the regression probe with the headers and shared library from the same Debian build.
RUN --network=none --mount=type=tmpfs,target=/probe \
    dpkg-deb -x /build/libssl-dev_*_amd64.deb /probe \
    && dpkg-deb -x /out/packages/libssl3t64_*_amd64.deb /probe \
    && cc -O2 -Wall -Wextra -Werror -I/probe/usr/include -I/probe/usr/include/x86_64-linux-gnu \
       /openssl-patches/test-dgram-detect-peer.c /probe/usr/lib/x86_64-linux-gnu/libcrypto.so.3 \
       -o /out/provenance/test-dgram-detect-peer

FROM python-base AS openssl-backport
RUN --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
    --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends binutils \
    libssl3t64=3.5.10-1~deb13u1 openssl=3.5.10-1~deb13u1 openssl-provider-legacy=3.5.10-1~deb13u1
COPY --from=openssl-package-build /out/packages/ /out/packages/
COPY --from=openssl-package-build /out/provenance/ /out/provenance/
COPY --from=openssl-backport-build /out/provenance/test-dgram-detect-peer /build/test-dgram-detect-peer
COPY security/openssl-backport/check-backport.sh /openssl-patches/
RUN bash /openssl-patches/check-backport.sh

FROM native-build-inputs AS util-linux-backport
# Only liblastlog2 needs SQLite development files. Use the signed indexes above.
RUN --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    DEBIAN_FRONTEND=noninteractive apt-get build-dep -y --no-install-recommends \
        -P nocheck,nodoc util-linux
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
    apt-get update && apt-get install -y --no-install-recommends dpkg-dev gcc libc6-dev make patch xz-utils
# An optional local archive covers proxies that repeatedly truncate upstream downloads.
RUN --mount=type=bind,from=cpython-source,target=/source \
    digest=abb0102e6d4ae027509bcb82327d9dd85515b44a3ba8ad538cfc5e9847029f68; \
    if [ -f /source/Python-3.13.18.tar.xz ]; then \
      cp /source/Python-3.13.18.tar.xz /tmp/Python-3.13.18.tar.xz; \
    else \
      for attempt in 1 2 3; do \
        timeout 180 /usr/lib/apt/apt-helper -o Acquire::Retries=0 -o Acquire::https::Timeout=20 \
          download-file https://www.python.org/ftp/python/3.13.18/Python-3.13.18.tar.xz \
          /tmp/Python-3.13.18.tar.xz "SHA256:$digest" && break; \
        test "$attempt" -lt 3 || exit 1; \
      done; \
    fi \
    && echo "$digest  /tmp/Python-3.13.18.tar.xz" | sha256sum -c -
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

FROM cpython-backport AS pillow-backport
WORKDIR /pillow
COPY security/pillow-backport/ ./
RUN python backport.py --compile

FROM python-base AS python-dependencies
COPY --from=cpython-backport /out/libpython3.13.so.1.0 /usr/local/lib/libpython3.13.so.1.0
COPY --from=cpython-backport /out/lib-dynload/ /usr/local/lib/python3.13/lib-dynload/
COPY --from=cpython-backport /out/http/ /usr/local/lib/python3.13/http/
COPY --from=cpython-backport /out/stdlib/ /usr/local/lib/python3.13/
COPY --from=cpython-backport /out/provenance/ /usr/local/share/tripplanner/cpython-backports/
WORKDIR /app
COPY requirements.txt requirements-lock.txt requirements-no-orjson.txt install_requirements.py ./
# Use the same installer as host development without shipping the compiler.
RUN --mount=type=bind,from=pillow-backport,source=/pillow,target=/app/security/pillow-backport \
    --mount=type=cache,target=/root/.cache/pip \
    for attempt in 1 2 3; do \
      pip install --retries 5 --timeout 120 --upgrade pip==26.2.2 setuptools==84.2.1 \
        && python install_requirements.py --docker-build --retries 5 --timeout 120 && exit 0; \
      if [ "$attempt" -lt 3 ]; then sleep 2; fi; \
    done; exit 1

FROM native-build-inputs AS libpq-client
WORKDIR /build/libpq
RUN --mount=type=cache,id=trip-agent-trixie-archives,target=/var/cache/apt/archives,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends libssl-dev bison
COPY security/libpq/inputs.sha256 ./
RUN set -eu; while read -r digest file; do \
        timeout 240 /usr/lib/apt/apt-helper -o Acquire::Retries=2 -o Acquire::https::Timeout=20 \
            download-file "https://deb.debian.org/debian/pool/main/p/postgresql-17/$file" "$file" "SHA256:$digest"; \
    done < inputs.sha256; sha256sum -c inputs.sha256
COPY security/libpq/build.sh ./
RUN bash build.sh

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
RUN --mount=type=bind,source=runtime-security-packages.json,target=/tmp/runtime-security-packages.json \
    --mount=type=bind,source=scripts/install_runtime_security_patches.py,target=/tmp/install_runtime_security_patches.py \
    --mount=type=cache,id=trip-agent-trixie-lists,target=/var/lib/apt/lists,sharing=locked \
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
COPY --from=libpq-client /out/libpq/ /tmp/native-backports/
RUN DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove /tmp/native-backports/*.deb \
    && rm -rf /tmp/native-backports
RUN test "$(dpkg-query -W -f='${Version}' libpq5)" = '17.12-0+deb13u1+trip1'
ENV PSYCOPG_IMPL=python
RUN python -c "import psycopg, pgvector; from psycopg import pq; assert psycopg.__version__ == '3.3.10' and pq.__impl__ == 'python' and pq.version() == 170012" \
    && python -m pip check
# Debian slim only keeps /usr/share/doc/*/copyright. Preserve the complete
# upstream text independently of dpkg's optional documentation filtering.
COPY --from=libpq-client /build/libpq/source/COPYRIGHT /usr/local/share/tripplanner/libpq/COPYRIGHT
COPY --from=pam-backport /out/provenance/ /usr/local/share/tripplanner/pam-backport/
COPY --from=dash-backport /out/provenance/ /usr/local/share/tripplanner/dash-backport/
COPY --from=openssl-backport /out/provenance/ /usr/local/share/tripplanner/openssl-backport/
COPY --from=glibc-backport /hardening-proof/ /usr/local/share/tripplanner/glibc-hardening/
# 2. 复制应用代码
COPY app ./app
COPY scripts/backup_agent_database.py scripts/deployment_assets.py scripts/initialize_agent_storage.py scripts/operational_alert_receiver.py scripts/prepare_java_deployment.py scripts/provision_agent_database.py scripts/restrict_runtime_tools.py ./scripts/
# 手工维护的旅游知识随镜像发布；运行数据通过 Compose 绑定到宿主机持久化。
COPY data/knowledge ./data/knowledge

# 3. 非 root 用户运行；显式挂载的数据目录仍可按授权权限读写。
RUN (id -u appuser >/dev/null 2>&1 || useradd -m -K SUB_UID_COUNT=0 -K SUB_GID_COUNT=0 appuser) \
    && mkdir -p logs data/chroma runtime \
    && chown -R appuser:appuser /app
# Apply after the final ownership setup; retain runtime libraries and inventory
# tooling, and record actual removed binaries/aliases without erasing metadata.
# The runtime removes Perl and the OpenSSL CLI. Remove their unused scripts too.
RUN test "$(readlink /usr/lib/ssl/misc/tsget)" = tsget.pl \
    && rm /usr/bin/c_rehash /usr/lib/ssl/misc/CA.pl /usr/lib/ssl/misc/tsget /usr/lib/ssl/misc/tsget.pl
# Keep dpkg metadata for the final scanner.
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
