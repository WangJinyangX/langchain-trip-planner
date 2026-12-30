# OpenSSL 3.5.10 on Debian trixie

The build starts with Debian source `3.5.10-1~deb13u1`. APT checks the signed
index. `sources.sha256` binds the source descriptor, detached signature,
upstream archive and Debian packaging. Keep Debian's configuration, quilt
series and test suite. The Debian changelog lists the upstream fixes that
supersede the earlier 3.5.9 patch set.

The `trip-agent-openssl-sources` BuildKit cache keeps APT source downloads
between builds. APT still resolves the pinned revision against signed indexes.
Only the four files checked against `sources.sha256` enter the build directory.

The downstream revision `3.5.10-1~deb13u1+trip1` retains three changes.
Their original numbers and digests in `patches.sha256` preserve provenance.

- 0014 checks the result length for Base64 encoding.
  [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2026-121481) · [Upstream proposal](https://github.com/openssl/openssl/pull/33652)
- 0017 retains the DTLS state change from the [stable branch proposal](https://github.com/openssl/openssl/pull/33729).
- 0020 retains the [OpenSSL maintenance change](https://github.com/openssl/openssl/commit/7b8b76968ed09e0d9b9e4a920f269c4b639953f9) for [CVE-2026-120664](https://security-tracker.debian.org/tracker/CVE-2026-120664).

Debian 3.5.10 already includes the BIO peer detection fix. The IPv4/IPv6
regression must pass before and after installing the matching `libssl3t64`,
`openssl` and `openssl-provider-legacy` packages. Compare SONAMEs and
exported symbols against the unchanged Debian build. Check the three runtime
binaries, both providers, package metadata and removal of the CLI in the
actual final image. The runtime also removes the Perl helpers `c_rehash`,
`CA.pl`, `tsget.pl` and the `tsget` symlink. Check for broken links as well.
Historical 3.5.9 evidence belongs to the earlier release.

Use a changelog date and `SOURCE_DATE_EPOCH` that precede the build.
Debian packaging caps later file timestamps at this epoch. Earlier timestamps
can still change the package digest. Compare all three package checksums and
the installed libraries across builds. Extract `/build/trip-openssl-build.log`
from the `openssl-package-build` stage to review the distribution test results
and skips even when the build console truncates output.
