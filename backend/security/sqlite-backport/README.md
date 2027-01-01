# Debian SQLite downstream library

The Debian 13 amd64 Agent installs `libsqlite3-0 3.55.0-1+trip2`. The
[package lock](../../runtime-security-packages.json) selects the official
[Debian Snapshot](https://snapshot.debian.org/package/sqlite3/3.55.0-1/).
The [Dockerfile](../../Dockerfile) builds only the shared library from
the same source and packaging series with three FTS5 patch files. It preserves
the Debian SONAME, dependency declarations and copyright notices. The
package version, maintainer, checksums and installed size reflect the rebuild.
SQLite is public domain. Debian packaging retains its original terms.

## v0.5.0 FTS5 updates

The third patch carries six production hunks from the upstream
[FTS5 synchronization fix](https://github.com/sqlite/sqlite/commit/775866a8b0cc2640e487c8cea2eefb084a642273)
and [rank cursor fix](https://github.com/sqlite/sqlite/commit/106755d1166e88aeb9bb2e97647514871af46204).
Debian links these changes to
[CVE-2026-161338](https://security-tracker.debian.org/tracker/CVE-2026-161338)
and [CVE-2026-161339](https://security-tracker.debian.org/tracker/CVE-2026-161339).
The build checks the four affected source files before and after applying
the patch without fuzz. The Python ABI test checks normal savepoint rollback,
ranked search and index integrity with FTS5 enabled.

## v0.4.0 applicability

Debian records [CVE-2026-159502](https://security-tracker.debian.org/tracker/CVE-2026-159502),
[CVE-2026-159503](https://security-tracker.debian.org/tracker/CVE-2026-159503) and
[CVE-2026-159504](https://security-tracker.debian.org/tracker/CVE-2026-159504)
as fixed in 3.55.0-1. The image policy checks the installed downstream revision
and library digest. The historical Chroma check below applies to earlier releases.
For PostgreSQL deployments see the [Agent runtime review](../../../docs/evidence/security-v0.4.0/agent-runtime-paths.md)
for the separate, still open CVE-2021-45346 applicability assessment.

## Reviewed inputs

The 2026-12-22 08:14 UTC Debian sid InRelease verified with the Debian
archive keyring. Its amd64 Packages.xz SHA-256 was
`63d064de51f278636ffe7df2ca386a9980234ff15da878e548c26363fb3b4253`.
The signed index and Snapshot agree on the 1,041,360-byte binary package
and its locked digest. The original ELF has SHA-256
`83dc2d9ee954b96caa94f2c4d7acb4d2bb8313015d92c6f7e879b7d69b676ea5`.
The Debian source descriptor covers the source and packaging archives.
The [Debian tracker](https://security-tracker.debian.org/tracker/source-package/sqlite3)
records the nine CVE-2026-156327 through CVE-2026-156335 fixes in 3.55.0-1.
The [previous recovery patch](https://github.com/sqlite/sqlite/compare/ccfe1dfde637fcb4da93ad07dbd213f83606bde0...version-3.55.0)
is already upstream. The release and Debian source have identical
`ext/recover/sqlite3recover.c`. The shell and recovery command remain absent.

## Retained fixes and checks

The Debian release still lacks the production changes for CVE-2026-152923
and CVE-2026-154739 through CVE-2026-154742. Apply the five Debian patches
first, then the production C and header changes from
[3504ed0](https://github.com/sqlite/sqlite/commit/3504ed01978e059f6cdc1610d91e6ce77b59cd2b),
[028c36f](https://github.com/sqlite/sqlite/commit/028c36f0c9d947aae67fe00aa37b7464c6596d7a),
[2e21a28](https://github.com/sqlite/sqlite/commit/2e21a28e8d6f579abceae3e995797a866e83356e)
and [2f98790](https://github.com/sqlite/sqlite/commit/2f98790dd224128726c92a5771334d50fbab5f3a).
All twelve production hunks match upstream. The 3.54.1 spelling adjustment
in the context of `fts5_config.c` is no longer needed. Verify zero fuzz,
the six patched files, stripped ELF, installed package identity, Python
FTS5 consumer, existing Chroma indexes and all-severity image scan before
accepting a candidate. Retire this revision when an independently verified
replacement includes the fixes.

Earlier reviews describe the [3.54.1 build and patch set](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.3.2/backend/security/sqlite-backport).
