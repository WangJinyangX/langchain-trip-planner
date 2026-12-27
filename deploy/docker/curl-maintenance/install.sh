#!/bin/sh
# Install only matching, locally signed packages into the existing runtime.
set -eu
root=/tmp/trip-curl
. "$root/provenance/source.lock"
test "$(apk --print-arch)" = x86_64
apk --no-network info -e "libcurl=$BASE_VERSION" > /dev/null
# Do not leave other old packages from the same origin partly upgraded.
awk 'BEGIN {RS=""; FS="\n"} {
    pkg=""; origin="";
    for(i=1;i<=NF;i++){if($i~/^P:/)pkg=substr($i,3); if($i~/^o:/)origin=substr($i,3)}
    if(origin=="curl" && pkg!="curl" && pkg!="libcurl") exit 1;
}' /lib/apk/db/installed
scratch=$(mktemp -d /tmp/trip-curl-runtime.XXXXXX)
trap 'case "$scratch" in /tmp/trip-curl-runtime.*) rm -f -- "$scratch/old" "$scratch/new"; rmdir "$scratch";; esac' EXIT HUP INT TERM
base_upstream=$(printf '%s' "$BASE_VERSION" | sed 's/-r0$//')
"$root/runtime-version-probe" "$base_upstream" > "$scratch/old"
set -- "$root/packages/libcurl-$PACKAGE_VERSION.apk"
has_cli=no
if apk --no-network info -e curl > /dev/null; then
    apk --no-network info -e "curl=$BASE_VERSION" > /dev/null
    set -- "$@" "$root/packages/curl-$PACKAGE_VERSION.apk"
    has_cli=yes
fi
(cd "$root/packages" && sha256sum -c "$root/provenance/package-sha256.txt")
apk --keys-dir "$root/keys" verify "$@"
apk --repositories-file /dev/null --keys-dir "$root/keys" add --no-network --no-cache "$@"
apk --no-network info -e "libcurl=$PACKAGE_VERSION" > /dev/null
if [ "$has_cli" = yes ]; then
    apk --no-network info -e "curl=$PACKAGE_VERSION" > /dev/null
    curl --version | head -n1 | grep -Eq '^curl 8\.24\.0([[:space:]]|$)'
else
    if apk --no-network info -e curl > /dev/null; then
        echo 'Unexpected added Curl command package' >&2
        exit 1
    fi
fi
"$root/runtime-version-probe" "$UPSTREAM_VERSION" > "$scratch/new"
# No baseline protocol or feature may disappear. New upstream capabilities are
# permitted, but the original runtime functionality must be retained.
test -s "$scratch/old" && test -s "$scratch/new"
awk 'NR==FNR {seen[$0]=1; next} !($0 in seen) {missing=1} END {exit missing}' "$scratch/new" "$scratch/old"
library=$(readlink -f /usr/lib/libcurl.so.4)
case "$library" in /usr/lib/libcurl.so.4.*) ;; *) echo 'Unexpected libcurl runtime target' >&2; exit 1;; esac
test -f "$library"
proof=/usr/local/share/tripplanner/curl-maintenance
mkdir -p "$proof"
cp "$root"/provenance/* "$proof"/
cp "$scratch/old" "$proof/baseline-capabilities.txt"
cp "$scratch/new" "$proof/runtime-capabilities.txt"
sha256sum "$library" > "$proof/runtime-sha256.txt"
if [ "$has_cli" = yes ]; then sha256sum /usr/bin/curl >> "$proof/runtime-sha256.txt"; fi
printf 'upstream_version=%s\npackage_version=%s\ncurl_cli_installed=%s\n' "$UPSTREAM_VERSION" "$PACKAGE_VERSION" "$has_cli" > "$proof/runtime-version.txt"
