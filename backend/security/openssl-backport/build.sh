#!/bin/bash
set -euo pipefail
cd /openssl-patches
sha256sum -c patches.sha256
cd /build/openssl-3.5.10
for patch in /openssl-patches/patches/*.patch; do
  patch --batch --fuzz=0 -p1 < "$patch"
done
python3 - <<'PY'
from pathlib import Path
path = Path('debian/changelog')
path.write_text('openssl (3.5.10-1~deb13u1+trip2) trixie-security; urgency=high\n\n'
                '  * Retain the downstream fixes for CVE-2026-121481, CVE-2026-95690\n'
                '    and CVE-2026-120664 on top of Debian 3.5.10.\n'
                '  * Apply the four upstream 3.5 branch fixes from 29 December.\n\n'
                ' -- Trip Planner Security <security@tripplanner.invalid>  Thu, 31 Dec 2026 00:00:00 +0000\n\n'
                + path.read_text())
PY
export DEB_BUILD_OPTIONS='parallel=2 nodoc'
export SOURCE_DATE_EPOCH=1798675200
# Keep the complete Debian source build and tests; only documentation is omitted.
# Keep the full test log in this build stage even when the console is truncated.
dpkg-buildpackage -b -uc -us -d 2>&1 | tee /build/trip-openssl-build.log
for package in libssl3t64 openssl openssl-provider-legacy; do
  file="/build/${package}_3.5.10-1~deb13u1+trip2_amd64.deb"
  test -s "$file"
  cp "$file" /out/packages/
done
cp /openssl-patches/sources.sha256 /out/provenance/
cp /openssl-patches/patches.sha256 /out/provenance/
cp /openssl-patches/patches/*.patch /out/provenance/
cp debian/copyright /out/provenance/DEBIAN-COPYRIGHT
cp debian/changelog /out/provenance/DEBIAN-CHANGELOG
cp debian/patches/series /out/provenance/DEBIAN-PATCH-SERIES
sha256sum /out/packages/*.deb > /out/provenance/package-sha256.txt
printf 'Debian OpenSSL package build completed with retained Debian patch series\n'
