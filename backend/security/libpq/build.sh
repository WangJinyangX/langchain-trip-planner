#!/bin/bash
# Build only libpq. PostgreSQL uses SCRAM over TCP in this deployment.
# Do not ship unused Kerberos, LDAP or SASL clients in the Agent.
set -euo pipefail
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1794873600
version=17.12-0+deb13u1
test "$(dpkg --print-architecture)" = amd64
cd /build/libpq
sha256sum -c inputs.sha256
# Authenticate all source files against APT's signed Debian source index.
apt-cache showsrc postgresql-17 > sources
while read -r digest file; do
    grep -Fx " $digest $(stat -c %s "$file") $file" sources
done < inputs.sha256
dpkg-source -x "postgresql-17_$version.dsc" source
cd source
test "$(dpkg-parsechangelog -S Version)" = "$version"
export CFLAGS="$(dpkg-buildflags --get CFLAGS)"
export CPPFLAGS="$(dpkg-buildflags --get CPPFLAGS)"
export LDFLAGS="$(dpkg-buildflags --get LDFLAGS)"
./configure --prefix=/usr --libdir=/usr/lib/x86_64-linux-gnu --sysconfdir=/etc/postgresql-common \
    --with-ssl=openssl --without-gssapi --without-ldap --without-icu --without-readline
make -j2 -C src/backend generated-headers
make -j2 -C src/interfaces/libpq
lib=libpq.so.5.17
cd src/interfaces/libpq
test -f "$lib"
readelf -d "$lib" | grep -F 'Library soname: [libpq.so.5]'
readelf -d "$lib" | sed -n 's/^.*Shared library: \[\(.*\)\]/\1/p' | sort > needed
printf '%s\n' libc.so.6 libcrypto.so.3 libm.so.6 libssl.so.3 | diff -u - needed
root=/build/libpq/package
dir=usr/lib/x86_64-linux-gnu
install -d "$root/DEBIAN" "$root/$dir" "$root/usr/share/doc/libpq5" /out/libpq
install -s -m 0644 "$lib" "$root/$dir/$lib"
ln -s "$lib" "$root/$dir/libpq.so.5"
install -m 0644 ../../../debian/copyright "$root/usr/share/doc/libpq5/copyright"
install -m 0644 ../../../COPYRIGHT "$root/usr/share/doc/libpq5/COPYRIGHT.postgresql"
cd ../../..
depends=$(dpkg-shlibdeps -O -e"src/interfaces/libpq/$lib" | sed -n 's/^shlibs:Depends=//p')
test -n "$depends"
cat > "$root/DEBIAN/control" <<EOF
Package: libpq5
Source: postgresql-17 ($version)
Version: $version+trip1
Architecture: amd64
Multi-Arch: same
Maintainer: Trip Planner downstream build <build@tripplanner.invalid>
Depends: $depends
Description: PostgreSQL client library for the Trip Planner Agent (OpenSSL, no GSSAPI or LDAP)
EOF
cd "$root"
md5sum "$dir/$lib" usr/share/doc/libpq5/* > DEBIAN/md5sums
dpkg-deb --root-owner-group --build . /out/libpq/libpq5.deb
