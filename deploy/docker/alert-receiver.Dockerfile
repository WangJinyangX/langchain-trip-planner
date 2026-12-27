# Build from the repository root; the receiver uses only Python's standard library.
ARG PYTHON_BASE=python:3.13.18-alpine3.24@sha256:1e1f6334529d1fb26a2ef619d7cffb30a7c7d7cc1cc7338ebee283a58d1aeaca
FROM ${PYTHON_BASE} AS python-upstream
FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS openssl-security
RUN apk upgrade --no-cache && apk add --no-cache alpine-sdk linux-headers perl
COPY deploy/docker/openssl-backport /trip-openssl
RUN --mount=type=cache,id=trip-alpine-openssl-source,target=/sources,sharing=locked \
    sh /trip-openssl/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS busybox-security
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk linux-headers openssl-dev utmps-dev utmps-static perl zip
COPY deploy/docker/busybox-backport /trip-busybox
RUN sh /trip-busybox/build.sh

FROM busybox-security AS cpython-security
# Use the existing Alpine SDK and the official Python headers and configuration
# to rebuild the patched shared library and socket extension.
COPY --from=python-upstream /usr/local/ /usr/local/
RUN apk add --no-cache bluez-dev gdbm libbz2 libffi libncursesw libpanelw libuuid readline sqlite-libs xz
ADD --checksum=sha256:abb0102e6d4ae027509bcb82327d9dd85515b44a3ba8ad538cfc5e9847029f68 https://www.python.org/ftp/python/3.13.18/Python-3.13.18.tar.xz /tmp/Python-3.13.18.tar.xz
COPY backend/security/cpython-backports/*.patch \
    backend/security/cpython-backports/patches.sha256 \
    backend/security/cpython-backports/README.md \
    backend/security/cpython-backports/build.sh /patches/
RUN sh /patches/build.sh alpine
COPY backend/security/cpython-backports/test.sh /patches/
RUN sh /patches/test.sh

FROM ${PYTHON_BASE}
RUN apk upgrade --no-cache && apk add --no-cache 'zlib>=1.4-r0' \
    && python -m pip uninstall --yes pip setuptools \
    && apk add --no-cache gdbm libbz2 libcrypto3 libffi libncursesw libpanelw libssl3 libuuid readline xz-libs \
    && apk del .python-rundeps sqlite-libs \
    && rm -rf /usr/local/lib/python3.13/sqlite3 \
    && rm /usr/local/lib/python3.13/lib-dynload/_sqlite3*.so \
    && python -c "import http.server, json, hashlib, signal, importlib.util; assert importlib.util.find_spec('sqlite3') is None; assert importlib.util.find_spec('_sqlite3') is None" \
    && mkdir -p /inbox && chown 1000:1000 /inbox
COPY --from=busybox-security /out/ /tmp/trip-busybox/
RUN sh /tmp/trip-busybox/install.sh && rm -rf /tmp/trip-busybox
RUN --mount=type=bind,from=openssl-security,source=/out,target=/tmp/trip-openssl \
    sh /tmp/trip-openssl/install.sh
COPY --from=cpython-security /out/libpython3.13.so.1.0 /usr/local/lib/libpython3.13.so.1.0
COPY --from=cpython-security /out/lib-dynload/ /usr/local/lib/python3.13/lib-dynload/
COPY --from=cpython-security /out/http/ /usr/local/lib/python3.13/http/
COPY --from=cpython-security /out/stdlib/ /usr/local/lib/python3.13/
COPY --from=cpython-security /out/provenance/ /usr/local/share/tripplanner/cpython-backports/
WORKDIR /app
COPY backend/scripts/operational_alert_receiver.py /app/receiver.py
ENV ALERT_INBOX=/inbox/alerts.jsonl PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
EXPOSE 9088
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.source="https://github.com/WangJinyangX/langchain-trip-planner"
ENTRYPOINT ["python", "/app/receiver.py"]
