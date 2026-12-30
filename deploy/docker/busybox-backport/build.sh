#!/bin/sh
set -eu
. /trip-busybox/source.lock
export SOURCE_DATE_EPOCH
mkdir -p /work/main/busybox /var/cache/distfiles /out/packages /out/keys /out/provenance
# The observed source transfer closed at 96%; retain its partial bytes and
# bound resumption. The mandatory original checksums below still gate use.
fetch_source() {
    for attempt in 1 2 3; do
        wget -c -T 60 -O "$2" "$1" && return 0
        test "$attempt" -lt 3 || return 1
    done
}
echo "$APKBUILD_SHA256  /trip-busybox/aports-busybox.tar.gz" | sha256sum -c -
tar -xzf /trip-busybox/aports-busybox.tar.gz --strip-components=3 -C /work/main/busybox
fetch_source "https://distfiles.alpinelinux.org/distfiles/v3.24/busybox-$UPSTREAM_VERSION.tar.bz2" "/var/cache/distfiles/busybox-$UPSTREAM_VERSION.tar.bz2"
echo "$UPSTREAM_SHA256  /var/cache/distfiles/busybox-$UPSTREAM_VERSION.tar.bz2" | sha256sum -c -
cd /work/main/busybox
grep -qx 'pkgver=1.37.0' APKBUILD
grep -qx 'pkgrel=35' APKBUILD
# Verify every original Alpine input before making the downstream recipe.
abuild -F verify
# r35 already includes this change. Check the reviewed copy without applying it twice.
cmp /trip-busybox/CVE-2025-60876.patch 0044-wget-control-chars-or-spaces-in-url.patch
# Runtime probes need unauthenticated HTTP only. Do not compile URL credentials
# or FTP into wget. The loopback httpd fixture below belongs to the builder.
grep -qx 'CONFIG_FEATURE_WGET_AUTHENTICATION=y' busyboxconfig
grep -qx 'CONFIG_FEATURE_WGET_FTP=y' busyboxconfig
sed -i \
    -e 's/^CONFIG_FEATURE_WGET_AUTHENTICATION=y$/# CONFIG_FEATURE_WGET_AUTHENTICATION is not set/' \
    -e 's/^CONFIG_FEATURE_WGET_FTP=y$/# CONFIG_FEATURE_WGET_FTP is not set/' busyboxconfig
grep -qx '# CONFIG_HTTPD is not set' busyboxconfig
grep -qx '# CONFIG_FEATURE_HTTPD_CGI is not set' busyboxconfig
sed -i \
    -e "s/^pkgver=1.37.0$/_upstream=1.37.0\npkgver=$PACKAGE_VERSION/" \
    -e 's/^pkgrel=35$/pkgrel=0/' \
    -e 's@busybox-$pkgver.tar.bz2@busybox-$_upstream.tar.bz2@' \
    -e 's/^# Maintainer:/# Upstream maintainer:/' \
    -e '/^check() {$/a\
\tcp "$_dyndir"/include/autoconf.h /tmp/trip-dynamic-config.h || return 1' \
    -e '/^prepare() {$/a\
\tlocal wget_test\
\tfor wget_test in wget--O-overrides--P wget-handles-empty-path wget-retrieves-google-index wget-supports--P; do\
\t\tsed -i "s@http://www.google.com@http://127.0.0.1:18809@g" "$builddir/testsuite/wget/$wget_test" || return 1\
\tdone' \
    APKBUILD
cat >> APKBUILD <<'RECIPE'

# Trip Planner downstream rebuild; original Alpine sources and tests retained.
maintainer="Trip Planner downstream build <build@tripplanner.invalid>"
builddir="$srcdir/busybox-$_upstream"
RECIPE
export PACKAGER='Trip Planner downstream build <build@tripplanner.invalid>'
abuild-keygen -a -n
cp /root/.abuild/*.pub /etc/apk/keys/
abuild -F checksum
# Keep the four real wget tests while removing their public-site dependency.
apk add --no-cache busybox-extras
mkdir -p /tmp/wget-fixture
printf '%s\n' 'BusyBox wget test fixture' > /tmp/wget-fixture/index.html
busybox-extras httpd -f -p 127.0.0.1:18809 -h /tmp/wget-fixture &
fixture_pid=$!
trap 'kill "$fixture_pid" 2>/dev/null || true' EXIT
for attempt in 1 2 3 4 5; do
    if [ "$(wget -T 2 -qO- http://127.0.0.1:18809/)" = 'BusyBox wget test fixture' ]; then
        break
    fi
    test "$attempt" -lt 5 || exit 1
    sleep 1
done
abuild -F
# Only the dynamic main applet binary ships. Check its generated feature macros.
for feature in WGET FEATURE_WGET_AUTHENTICATION FEATURE_WGET_FTP HTTPD FEATURE_HTTPD_CGI; do
    enabled=0
    if [ "$feature" = WGET ]; then enabled=1; fi
    grep -x "#define ENABLE_$feature $enabled" /tmp/trip-dynamic-config.h >> /out/provenance/runtime-features.txt
done
kill "$fixture_pid"
wait "$fixture_pid" || true
trap - EXIT
for name in busybox busybox-binsh ssl_client; do
    package="/root/packages/$(basename "$(dirname "$PWD")")/$(apk --print-arch)/$name-$PACKAGE_VERSION-r0.apk"
    test -f "$package"
    cp "$package" /out/packages/
done
cp /root/.abuild/*.pub /out/keys/
cp APKBUILD busyboxconfig /trip-busybox/source.lock /trip-busybox/CVE-2025-60876.patch \
    /trip-busybox/aports-busybox.tar.gz /out/provenance/
sha256sum /out/packages/*.apk > /out/provenance/package-sha256.txt
cp /trip-busybox/install.sh /out/install.sh
