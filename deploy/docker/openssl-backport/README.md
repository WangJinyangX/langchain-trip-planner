# Alpine OpenSSL 3.5.10 backport

The source lock binds Alpine 3.24's signed package revision `3.5.10-r0` and the
exact aports commit `cfb6d6707229d0229667025f983ba271d3c02bec`. The upstream
source archive is verified against Alpine's SHA-512 in the APKBUILD and the
project's SHA-256 in the lock. The recipe retains Alpine's build configuration,
auxv patch and test suite. [Alpine package source](https://github.com/alpinelinux/aports/tree/cfb6d6707229d0229667025f983ba271d3c02bec/main/openssl).

OpenSSL 3.5.10 includes the fixes previously carried here for CVE-2026-107493,
CVE-2026-121482, CVE-2026-124709, CVE-2026-35190, CVE-2026-107494 and
CVE-2026-84786. The downstream recipe keeps the previously reviewed production
change for CVE-2026-95690 while the upstream stable-branch proposal is pending.
[Upstream release](https://github.com/openssl/openssl/releases/tag/openssl-3.5.10).
[DTLS backport proposal](https://github.com/openssl/openssl/pull/33729).

Patch 0020 applies the [OpenSSL 3.5 fix for CVE-2026-120664](https://github.com/openssl/openssl/commit/7b8b76968ed09e0d9b9e4a920f269c4b639953f9).
The recipe embeds the same patch bytes as the Debian build and verifies
their SHA-512 before applying the patch.

Patch 0021 carries the [29 December fixes](https://openssl-library.org/news/secadv/20261229.txt)
and the test expectation for the patched 3.5.10 provider. See the
[commit list](../../../backend/security/openssl-backport/README.md) for the
shared patch contents. The APKBUILD checks this patch separately by SHA-512.

The builder signs `3.5.10_p20261231-r0` with a per-build key. The installer
requires Alpine's exact base revision, then verifies the signature, installed
package versions and library hashes. Images with the OpenSSL CLI install the
matching CLI package. The final image records its recipe, source lock and ELF
digests. Grype findings remain visible and each applicable assessment binds
the exact installed package, ELF and source evidence.

The frontend and Java images consume this directory from the trip-alpine build context.
