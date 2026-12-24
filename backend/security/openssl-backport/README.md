# OpenSSL 3.5.9 Debian trixie security backport

This build retains Debian's `3.5.9-1~deb13u1` source, packaging, configuration,
and quilt series. The patch inventory includes the upstream and downstream
changes described below; the ordered set is pinned in the build manifest. The source descriptor, signature,
and both source archives are SHA-256 pinned in `sources.sha256`. Each patch is
pinned in `patches.sha256`.

The candidate binary package revision is `3.5.9-1~deb13u1+trip7`. The build installs the matching three
runtime packages together: `libssl3t64`, `openssl`, and
`openssl-provider-legacy`. Their SONAMEs and installed runtime tests must be
checked against the pre-backport Debian binaries before this package is used
in a release.

The patches include upstream regressions for the CMS invalid EC group order,
QUIC checked-out stream overlaps, AES-GCM-SIV nonce lengths, and AAD handling.
The upstream regression patches apply directly on the Debian 3.5.9 source.
The earlier AAD test adapter is preserved for the 3.5.7 release evidence.
The package also carries four repairs merged into the OpenSSL 3.5 branch.

- CVE-2026-124709. [OpenSSL change](https://github.com/openssl/openssl/commit/f3acb0a3328046741479482c51cec815839e1b05)
- CVE-2026-121482. [OpenSSL change](https://github.com/openssl/openssl/commit/468c287cf451a834b370b69ab321b8ffdfac23aa) and [regression](https://github.com/openssl/openssl/commit/1c65edebefa0dd11aa41cb1a31078ecd9c79d472)
- CVE-2026-107493. [OpenSSL change and regression](https://github.com/openssl/openssl/commit/c8f6d04f8e6d40b1bf83334e4a2ec9daf5943a3d)
- CVE-2026-35190. [OpenSSL change](https://github.com/openssl/openssl/commit/9491b0d9cc7950af1f3dc89499bd5433b9cd4f43)

`+trip3` adds a downstream check at `EVP_EncodeBlock()` so the encoded length
fits the API's `int` result before the scalar encoder writes output. Valid
inputs retain the existing behavior. Debian tracks the 3.5 package as affected,
and the upstream proposal is tracked separately. [Debian advisory](https://security-tracker.debian.org/tracker/CVE-2026-121481) · [OpenSSL proposal](https://github.com/openssl/openssl/pull/33652)

`+trip4` adds the production changes from three pinned OpenSSL proposals.
The QUIC backport omits the test-only counter. The DANE change retains
verification of a self-signed leaf when the trust store supplies its
certificate. The DTLS change stores received bytes during reassembly
before allocating the complete message. These are downstream backports
of changes under upstream review.

- [CVE-2026-107494 and upstream proposal](https://github.com/openssl/openssl/pull/33544)
- [CVE-2026-84786 and upstream proposal](https://github.com/openssl/openssl/pull/33634)
- [CVE-2026-95690 and upstream stable-branch proposal](https://github.com/openssl/openssl/pull/33729)

`+trip5` backports the [OpenSSL 3.5.10 fix for CVE-2026-84785](https://github.com/openssl/openssl/commit/7a14b6e410c881365881596231ea6f88e7d27c6e). The existing stream-reordering regression runs within the new bound.

`+trip6` adds the [OpenSSL 3.5.10 fix for CVE-2026-120666](https://github.com/openssl/openssl/commit/d48c5f13ade12430eb6ada25224ba04261310c41), retaining the Debian package and stable ABI checks.

`+trip7` adds the [OpenSSL 3.5 maintenance change](https://github.com/openssl/openssl/commit/7b8b76968ed09e0d9b9e4a920f269c4b639953f9) referenced by the [upstream advisory](https://openssl-library.org/news/vulnerabilities-3.5/). It is a downstream rebuild of the signed Debian source, not a new upstream or Debian release. The repository pins the exact upstream production diff in `patches.sha256`; the preceding patches are unchanged. A successful package build alone does not establish acceptance of an application image.
