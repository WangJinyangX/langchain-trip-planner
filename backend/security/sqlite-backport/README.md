# Debian SQLite downstream library

The Debian 13 amd64 Agent installs `libsqlite3-0 3.55.0-1+trip3`. The
[package lock](../../runtime-security-packages.json) selects the official
[Debian Snapshot](https://snapshot.debian.org/package/sqlite3/3.55.0-1/).
The [Dockerfile](../../Dockerfile) builds only the shared library from
the same source and packaging series with three FTS5 patch files and a fourth maintenance patch. It preserves
the Debian SONAME, dependency declarations and copyright notices. The
package version, maintainer, checksums and installed size reflect the rebuild.
SQLite is public domain. Debian packaging retains its original terms.

## v0.5.0 December 31 update

The fourth patch applies upstream production changes to FTS3, FTS5,
R-Tree, JSON, generated columns and table access checks. FTS3 needs the
earlier segment traversal change. The generated-column hunk uses the
3.55.0 surrounding lines and retains the upstream additions and removals.
The build checks the patch digest and all eight resulting source files.

| Advisory or prerequisite | SQLite commit |
| --- | --- |
| CVE-2026-162306 | [932afe8](https://github.com/sqlite/sqlite/commit/932afe8238c0ff7c665c6ec16d75119a6b361a18) |
| CVE-2026-162305 | [ed87e3c](https://github.com/sqlite/sqlite/commit/ed87e3c0f2c4b880f4fdfdcef80a1e073b90d051) |
| FTS3 prerequisite | [f2fdd38](https://github.com/sqlite/sqlite/commit/f2fdd38300f047659250b4da9cc2c2bf984ec21f) |
| CVE-2026-162307 | [2845f9e](https://github.com/sqlite/sqlite/commit/2845f9e77b8bbea9927bc3aca028824df69145ac) |
| CVE-2026-162442 | [318e80e](https://github.com/sqlite/sqlite/commit/318e80e8f8a1c16476597e17ad268405f91e638c) |
| CVE-2026-162312 | [7d7f091](https://github.com/sqlite/sqlite/commit/7d7f091ddeed8278646a999fd3c3e97cd189031a) |
| CVE-2026-162672 | [d2708a6](https://github.com/sqlite/sqlite/commit/d2708a67f8a10270ad563b2f21933a4caf580bcb) |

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
and library digest. The [Chroma upgrade check](../../../docs/operations/container-distribution.md#v033-升级与回退) applies to v0.3.3.
The [Agent runtime review](../../../docs/evidence/security-v0.4.0/agent-runtime-paths.md)
classifies CVE-2021-45346 as not affected by execution path only for the
reviewed serving image. It uses PostgreSQL for indexes and ledgers, accepts
neither user-supplied SQLite databases nor client SQL, and excludes the legacy
export tool. Keep the raw finding and recheck these conditions on each release.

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
FTS5 consumer, PostgreSQL index access and all-severity image scan before
accepting a candidate. Retire this revision when an independently verified
replacement includes the fixes.

Earlier reviews describe the [3.54.1 build and patch set](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.3.2/backend/security/sqlite-backport).
