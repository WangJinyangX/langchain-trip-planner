# Runtime input review, 2026-12-20

The [baseline run](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/50574195163)
used commit `980f064b4d12f7dbe7368afe222d8a55af305fc0`.
The following checks cover the changed inputs. The new candidate must still
match all package, installed-file, configuration and runtime predicates.

## Shared CPython build

The [upstream HTTP change](https://github.com/python/cpython/commit/03cc8bb1ea4d62d069124cebba437e2c7145021c)
applied with zero fuzz to the pinned 3.13.18 source after the previous
HTTP changes. It rejects conflicting response lengths. With the installed
module overlaid read-only in the earlier images, the Receiver HTTP suite
ran 149 tests with five skips and the 13 selected Agent HTTP tests passed.
Only the client module changes in each installed-file manifest. Its new SHA-256
is `5cc6aec537807c7ef7182b4db996105cef59c81773227fc547d3003f85fe35b9`.
The build retains the full standard library checks and installed-file verification.

## Receiver

The 27-package Alpine 3.24.4 inventory changed two versions compared with
the latest recorded Receiver. The APK signatures for `apk-tools` and
`libapk` 3.0.13-r0 verified with the image keys. The executable and shared
library from those archives match the exported filesystem byte for byte.
The checks still require exact package versions and architectures, ELF paths,
image configuration and file hashes. No other package change was observed.

## Agent

The [SQLite changes](../../../backend/security/sqlite-backport/README.md)
apply to the original Debian series and previous two backports. The build
checks all six changed FTS5 sources and the stripped amd64 shared library.
The isolated Debian install of `3.54.1-2+trip2` passed package checksums,
`dpkg -V` and dynamic linkage checks. The read-only library overlay passed
the Python FTS5 and native image consumer tests with networking disabled.
The package database from the previous Agent was replayed in this install.
Only the SQLite version changed, giving an expected database SHA-256 of
`b9a4bd0dfe139bf682071ada2364e169d29b8598443d16873e9a74b0c946ab98`.
This updates the database digest inside the restricted-tool manifest.
The 114 removed entries and absent paths must still match the final export.

The Agent application routes, embedded Chroma client, user and dependency
locks have no changes. The shared Python client now rejects ambiguous HTTP
framing before accepting a response body. The SQLite change affects FTS5
processing and leaves the existing package and application restrictions intact.
