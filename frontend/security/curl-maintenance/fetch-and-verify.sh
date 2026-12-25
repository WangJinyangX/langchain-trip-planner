#!/bin/sh
# Fetch only the exact official release; independently verify even cached bytes.
set -eu
root=/trip-curl
. "$root/source.lock"
test "$(apk --print-arch)" = x86_64
case "${1:-}" in
  --download|--verify-only) mode=$1 ;;
  *) echo 'Curl source verification requires an explicit mode' >&2; exit 1 ;;
esac
src="/sources/curl-$UPSTREAM_VERSION.tar.xz"
reference="/sources/curl-apkbuild-$OFFICIAL_RECIPE_COMMIT.reference"
mkdir -p /sources
# Read-only reference identity for the newer Alpine recipe. Its contents are
# neither copied to this project nor incorporated into the independent build.
if [ ! -f "$reference" ]; then
  test "$mode" = --download
  test ! -e "$reference.part"
  curl --fail --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 20 --max-time 120 --output "$reference.part" \
    "https://raw.githubusercontent.com/alpinelinux/aports/$OFFICIAL_RECIPE_COMMIT/main/curl/APKBUILD"
  echo "$OFFICIAL_RECIPE_SHA256  $reference.part" | sha256sum -c -
  mv "$reference.part" "$reference"
fi
echo "$OFFICIAL_RECIPE_SHA256  $reference" | sha256sum -c -
test "$(git hash-object "$reference")" = "$OFFICIAL_RECIPE_BLOB"
echo "$DOWNSTREAM_RECIPE_SHA256  $root/APKBUILD" | sha256sum -c -
echo "$SIGNATURE_SHA256  $root/curl-8.24.0.tar.xz.asc" | sha256sum -c -
echo "$PUBLIC_CERTIFICATE_SHA256  $root/release-public-certificate.asc" | sha256sum -c -
if [ ! -f "$src" ]; then
  test "$mode" = --download
  test ! -e "$src.part"
  curl --fail --location --proto '=https' --proto-redir '=https' \
    --connect-timeout 20 --max-time 180 --output "$src.part" \
    "https://curl.se/download/curl-$UPSTREAM_VERSION.tar.xz"
  echo "$UPSTREAM_SHA256  $src.part" | sha256sum -c -
  echo "$UPSTREAM_SHA512  $src.part" | sha512sum -c -
  mv "$src.part" "$src"
fi
test "$(wc -c < "$src" | tr -d '[:space:]')" = "$UPSTREAM_BYTES"
echo "$UPSTREAM_SHA256  $src" | sha256sum -c -
echo "$UPSTREAM_SHA512  $src" | sha512sum -c -
home=$(mktemp -d /tmp/trip-curl-gpg.XXXXXX)
trap 'case "$home" in /tmp/trip-curl-gpg.*) rm -rf -- "$home";; esac' EXIT HUP INT TERM
chmod 700 "$home"
gpg --batch --no-tty --homedir "$home" --import "$root/release-public-certificate.asc" > "$home/import.log" 2>&1
gpg --batch --no-tty --homedir "$home" --with-colons --fingerprint --list-keys > "$home/keys" 2>/dev/null
primary=$(awk -F: '$1=="pub"{pending=1;next} pending && $1=="fpr"{print $10;pending=0}' "$home/keys")
test "$primary" = "$PRIMARY_FINGERPRINT"
gpg --batch --no-tty --homedir "$home" --status-fd 1 --verify \
  "$root/curl-8.24.0.tar.xz.asc" "$src" > "$home/signature.status" 2>/dev/null
if grep -Eq '^\[GNUPG:\] (BADSIG|ERRSIG|NO_PUBKEY|REVKEYSIG|KEYREVOKED|EXPSIG|EXPKEYSIG|KEYEXPIRED|SIGEXPIRED|FAILURE|ERROR|BADARMOR|NODATA|UNEXPECTED)( |$)' "$home/signature.status"; then
  echo 'Official Curl signature has a rejected status' >&2
  exit 1
fi
test "$(grep -c '^\[GNUPG:\] VALIDSIG ' "$home/signature.status")" = 1
awk -v expected="$PRIMARY_FINGERPRINT" '$1=="[GNUPG:]" && $2=="VALIDSIG" && ($3==expected || $NF==expected) { valid++ } END { exit valid != 1 }' "$home/signature.status"
