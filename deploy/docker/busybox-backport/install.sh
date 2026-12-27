#!/bin/sh
set -eu
package_dir=/tmp/trip-busybox/packages
key_dir=/tmp/trip-busybox/keys
# Keep the runtime inventory identical to the reviewed three-package build.
if apk --no-network info -e busybox-extras > /dev/null; then
    printf '%s\n' 'BusyBox backport requires a runtime without busybox-extras' >&2
    exit 1
fi
if ! apk --no-network info -e 'busybox=1.37.0-r35' > /dev/null; then
    printf '%s\n' 'BusyBox backport requires the reviewed Alpine r35 package' >&2
    exit 1
fi
# This transaction uses only signed local packages and the installed package database.
apk --repositories-file /dev/null --keys-dir "$key_dir" add --no-network --no-cache "$package_dir"/*.apk
mkdir -p /usr/local/share/tripplanner/busybox-backport
cp /tmp/trip-busybox/provenance/* /usr/local/share/tripplanner/busybox-backport/
sha256sum /bin/busybox /usr/bin/ssl_client > /usr/local/share/tripplanner/busybox-backport/runtime-sha256.txt
apk --no-network info -e 'busybox=1.37.0_p20261218-r0' > /dev/null
