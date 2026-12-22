# Agent package and tool inventory, 2026-12-22

The [first scan](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51022726977/job/157526618584)
identified nine unresolved SQLite findings at `140be52`.
After the [SQLite update](../../../backend/security/sqlite-backport/README.md),
the [second scan](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51030611391/job/157553406286)
at `2c521bc` classified all 31 SQLite findings. It blocked 72 other matches
because the tool manifest still had the old package database binding.

| SHA-256 | Earlier build | Updated build |
| --- | --- | --- |
| Agent scan ZIP | `ad97b803fa1523a1240f143dbd33af2f02d628fb3f2d8912a8655d589f7fda5f` | `c1e530d73584d0b9c04081bc2c47ba83fe9b82b4acab51e1c19c0d2497178236` |
| Image ID | `0b539e4d3bb185ca16869565b5c350305b6b0e8c2d777a1838f17732ec2b059e` | `ec47d02458812b867fcfec61fb77a4a32df712f6b0866998850b22332ea081ce` |
| /var/lib/dpkg/status | `b9a4bd0dfe139bf682071ada2364e169d29b8598443d16873e9a74b0c946ab98` | `4d4cc43173020d425fc33735a28486230a604be95cb8e3cc33644c606faf89e2` |
| /usr/local/share/tripplanner/restricted-runtime-tools.json | `ff65c278c6ea132d2b3c9791819af0d311fefcf94f8ac02bca773d0ff64d396c` | `acf3301c74494c6af0a08b0013bc3d8b044d5246449037506152acc3ef8beee1` |
| SQLite shared library | `9798308d1e2cf8e46454e11e4951f467ece00ec76b4ef80db6698bd3abbee0c4` | `68135083a8018d23af81891e1bf39f4947d2a920704d9c47796abc39093643f2` |

Applying the independently rebuilt package's control metadata to the prior
status file changes only the libsqlite3-0 version and installed size
(1885 to 1921 KiB). The resulting digest reproduces the exported database.
Replacing only `package_database_sha256` in the previous tool manifest
reproduces its new digest. The restricted tools, removed entries and absence
checks are unchanged. Both command receipts passed.

The updated policy requires that exact manifest in 68 assessments. Replaying
the 249 original matches with the measured inventory restores 70 component
absence and two build configuration classifications. The other 177 results
are unchanged. Keep the raw findings and require a new scan of the final build.
