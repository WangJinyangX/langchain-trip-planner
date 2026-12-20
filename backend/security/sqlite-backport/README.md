# Debian SQLite downstream library

Build `libsqlite3-0 3.54.1-2+trip2` for the Debian 13 amd64 Agent only. The
[Dockerfile](../../Dockerfile) pins the Debian source, packaging series and
original binary package from [Debian Snapshot](https://snapshot.debian.org/package/sqlite3/3.54.1-2/).
The Debian build rules supply the shared library configuration and ABI. The
compiler and output hash are checked. The original package supplies its SONAME
link, dependency declarations and notices. The rebuild updates the installed
library, package checksums, size, maintainer and version.

The patches contain the production changes from the upstream SQLite commits
[ccfe1df](https://github.com/sqlite/sqlite/commit/ccfe1dfde637fcb4da93ad07dbd213f83606bde0)
and [3504ed0](https://github.com/sqlite/sqlite/commit/3504ed01978e059f6cdc1610d91e6ce77b59cd2b).
The build verifies their input and result bytes. It enables FTS5 and packages
only the library. The command-line shell and recovery command remain absent.
SQLite is public domain. Debian packaging retains its original terms.

The `+trip2` revision also applies the FTS5 production changes from
[028c36f](https://github.com/sqlite/sqlite/commit/028c36f0c9d947aae67fe00aa37b7464c6596d7a),
[2e21a28](https://github.com/sqlite/sqlite/commit/2e21a28e8d6f579abceae3e995797a866e83356e)
and [2f98790](https://github.com/sqlite/sqlite/commit/2f98790dd224128726c92a5771334d50fbab5f3a).
One context line in `fts5_config.c` uses the 3.54.1 spelling `*pbBadkey`.
All production additions and removals are identical to upstream.

The original signed-index package lock still applies before the local rebuild
is installed alongside the other native backports. Verify the final package
revision, actual ELF bytes, Python FTS5 consumer and full scanner output before
accepting a candidate. Remove the downstream revision only when the replacement
is reviewed against the same requirements.
