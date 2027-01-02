# OpenSSL 3.5.10 on Debian trixie

The build starts with Debian source `3.5.10-1~deb13u1`. APT checks the signed
index. `sources.sha256` binds the source descriptor, detached signature,
upstream archive and Debian packaging. Keep Debian's configuration, quilt
series and test suite. The Debian changelog lists the upstream fixes that
supersede the earlier 3.5.9 patch set.

The `trip-agent-openssl-sources` BuildKit cache keeps APT source downloads
between builds. APT still resolves the pinned revision against signed indexes.
Only the four files checked against `sources.sha256` enter the build directory.

The downstream revision `3.5.10-1~deb13u1+trip2` retains three changes.
Their original numbers and digests in `patches.sha256` preserve provenance.

- 0014 checks the result length for Base64 encoding.
  [Debian tracker](https://security-tracker.debian.org/tracker/CVE-2026-121481) · [Upstream proposal](https://github.com/openssl/openssl/pull/33652)
- 0017 retains the DTLS state change from the [stable branch proposal](https://github.com/openssl/openssl/pull/33729).
- 0020 retains the [OpenSSL maintenance change](https://github.com/openssl/openssl/commit/7b8b76968ed09e0d9b9e4a920f269c4b639953f9) for [CVE-2026-120664](https://security-tracker.debian.org/tracker/CVE-2026-120664).

Patch 0021 adds the four fixes listed in the
[29 December advisory](https://openssl-library.org/news/secadv/20261229.txt).
The 3.5 branch commits are applied in upstream order. Debian and Alpine
share these patch bytes while retaining their respective package builds.

The only local adjustment to 0021 is in `test/evp_libctx_test.c`.
The bundled 3.5.10 provider contains the reinitialization fix that the
upstream test expects from 3.5.11. For this build the test requires the
fixed behavior from 3.5.10. The provider version and test matrix stay
unchanged. This expectation applies only to the patched package.

| Advisory or test | OpenSSL 3.5 commit |
| --- | --- |
| CVE-2026-133887 | [1de0360](https://github.com/openssl/openssl/commit/1de0360563458bbcef1f0411bef00824f04601e1) |
| CVE-2026-72896 | [9174ab1](https://github.com/openssl/openssl/commit/9174ab1d126ac2b10b38c9ca825fa7330f4250f1) |
| Cipher reinitialization test | [26ab2fd](https://github.com/openssl/openssl/commit/26ab2fde0146d0322f46081d9473ea4a83b5bf51) |
| CVE-2026-107495 | [f89bf3e](https://github.com/openssl/openssl/commit/f89bf3e87a0927178b054f1de40df9b84c83b2f2) |
| CVE-2026-136763 | [03ac182](https://github.com/openssl/openssl/commit/03ac1828829ae7f5cc5a382cf91856ec474dd3b0) |

The patch takes production files and the existing test expectation change.
The manual page and the separate new test in 1de0360 are outside this patch.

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
