#!/bin/sh
# No network is available in this Docker build step; the exact source is cached.
set -eu
root=/trip-curl
. "$root/source.lock"
export SOURCE_DATE_EPOCH SRCDEST=/sources
export JOBS=4
export PACKAGER='Trip Planner downstream build <build@tripplanner.invalid>'
test "$(apk --print-arch)" = x86_64
sh "$root/fetch-and-verify.sh" --verify-only
mkdir -p /aports/curl /out/packages /out/keys /out/provenance
cp "$root/APKBUILD" /aports/curl/APKBUILD
cd /aports/curl
abuild -F verify
abuild-keygen -a -n
cp /root/.abuild/*.pub /etc/apk/keys/
# Use the ordinary upstream nonflaky test target. No external tests
# or custom vulnerability reproduction are added; the build is network-none.
abuild -F > /tmp/curl-package-build.log 2>&1 || {
    echo 'Official-source Curl package build or tests failed' >&2
    exit 1
}
for name in curl libcurl; do
    package="/root/packages/aports/x86_64/$name-$PACKAGE_VERSION.apk"
    test -f "$package"
    cp "$package" /out/packages/
done
cp /root/.abuild/*.pub /out/keys/
# A regular link/version/feature probe proves that the runtime loads the actual
# new libcurl, even in a service that uses only its library, not the curl CLI.
dev="/root/packages/aports/x86_64/curl-dev-$PACKAGE_VERSION.apk"
test -f "$dev"
apk --keys-dir /out/keys verify /out/packages/*.apk "$dev"
apk --repositories-file /dev/null --keys-dir /out/keys add --no-network --no-cache /out/packages/*.apk "$dev"
cc -O2 -Wall -Wextra -Werror "$root/runtime-version-probe.c" -o /out/runtime-version-probe -lcurl
/out/runtime-version-probe "$UPSTREAM_VERSION"
cp "$root/source.lock" "$root/APKBUILD" \
  "$root/curl-8.24.0.tar.xz.asc" "$root/release-public-certificate.asc" /out/provenance/
(cd /out/packages && sha256sum *.apk) > /out/provenance/package-sha256.txt
cp "$root/install.sh" /out/install.sh
