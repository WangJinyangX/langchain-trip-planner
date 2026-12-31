#!/bin/bash
set -euo pipefail
package_revision=trip4
base_version=2.41-12+deb13u6
case "${1:-}" in
  '') test "$#" -eq 0 ;;
  --hardening) test "$#" -eq 1; package_revision=trip6 ;;
  *) printf 'Usage: build-glibc.sh [--hardening]\n' >&2; exit 2 ;;
esac
cd /patches
sha256sum -c glibc-compatibility.sha256
cd /build/glibc-2.41
for patch_file in glibc-146837.patch glibc-146838.patch; do
  patch --batch --fuzz=0 -p1 < "/patches/patches/$patch_file"
done
if [ "$package_revision" = trip6 ]; then
  (cd /hardening && sha256sum -c hardening-patches.sha256)
  for patch_file in tls-guard.patch stack-randomization.patch arena-randomization.patch; do
    patch --batch --fuzz=0 -p1 < "/hardening/$patch_file"
  done
fi
python3 - "$base_version" "$package_revision" <<'PY'
from pathlib import Path
import sys
path = Path('debian/changelog')
base_version, package_revision = sys.argv[1:]
hardening = ('  * Add reviewed downstream x86-64 TLS guards, independently randomized\n'
             '    thread stacks without cache reuse, and randomized thread arenas.\n\n'
             if package_revision == 'trip6' else '')
path.write_text(f'glibc ({base_version}+{package_revision}) trixie; urgency=high\n\n'
                f'  * Rebase on Debian security update {base_version}.\n'
                '  * Restrict locale substitutions in catopen catalog paths.\n'
                '  * Backport the upstream CP1255 and CP1258 locale charmap correction.\n\n'
                + hardening
                + ' -- Trip Planner downstream build <build@tripplanner.invalid>  Thu, 10 Dec 2026 00:00:00 +0000\n\n'
                + path.read_text())
PY
export DEB_BUILD_OPTIONS='parallel=2 nocheck nobench'
export DEB_BUILD_PROFILES='nobiarch nocheck noudeb'
export SOURCE_DATE_EPOCH=1796860800
# Only runtime packages are installed; generating every locale is unnecessary.
make -f debian/rules build_libc
make -f debian/rules /build/glibc-2.41/stamp-dir/build_C.utf8
make -f debian/rules binaryinst_libc6 binaryinst_libc-bin
for library in libc.so.6 libresolv.so.2 ld-linux-x86-64.so.2; do
  nm -D --defined-only "/usr/lib/x86_64-linux-gnu/$library" | awk '{print $NF}' | sort -u > /build/glibc-before.symbols
  nm -D --defined-only "debian/libc6/usr/lib/x86_64-linux-gnu/$library" | awk '{print $NF}' | sort -u > /build/glibc-after.symbols
  comm -23 /build/glibc-before.symbols /build/glibc-after.symbols > /build/glibc-missing.symbols
  test ! -s /build/glibc-missing.symbols
done
cp "/build/libc6_${base_version}+${package_revision}_amd64.deb" /out/
cp "/build/libc-bin_${base_version}+${package_revision}_amd64.deb" /out/
