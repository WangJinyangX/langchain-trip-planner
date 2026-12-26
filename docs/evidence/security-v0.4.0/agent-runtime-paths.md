# Agent runtime review for v0.4.0

## Scope and reproduction

The examined Linux amd64 build used source 5cc1642f5099c00ebf73950d9c21811fa69196a7 and image ID sha256:4012010aa1152c083516f22bfcc0c2148ffda7c20c011839399f1645b23f91cf.
Grype 0.121.0 with the December 25 database reported 271 matches including 99 high or critical. The 17 matches discussed below concern nine existing Debian advisories. They remain in the raw scan. Two are low and fifteen are negligible. Severity does not determine applicability.

The scope is the default single-worker Uvicorn Agent, its readiness check and internal operations. The Agent mounts only its runtime DSN. The restricted entry point, app user, storage, capability and environment checks in the [runtime probe](../../../tools/runtime_constraint_probe.py) remain required. The image and container must both select the Python psycopg adapter and must have no nonempty LD_AUDIT override. Operator commands, alternate entry points, arbitrary plugins, replacement mounts and untrusted legacy database imports fall outside this assessment. Reassess if the image, loaded dependencies, input formats or execution profile change.

1. Export the stopped image and collect the [image policy inventory](../../../tools/image_policy.py). For each regular ELF file, inspect the dynamic section and undefined dynamic symbols with readelf. Resolve dependency names by installed basename and SONAME, retaining all matches. The export contained 1,029 ELF paths and 951 distinct binaries.
2. Start with all binaries under /app and /usr/local except the build evidence directory /usr/local/share/tripplanner. Include libpq explicitly because psycopg loads it dynamically. The 325 distinct roots reached 348 binaries. Only the optional Tk extension lacked Tcl/Tk libraries. Neither the Agent nor readiness uses that GUI extension.
3. Inspect the call sites, installed Python sources and explicit dynamic loading names alongside imports. The CPython SQLite extension imports sqlite3_open_v2 and sqlite3_deserialize. None of the 348 imports a POSIX regular expression entry point, glob, wordexp or a journal reader. Literal names can also be definitions or ordinary strings. The review does not assume that symbol tables alone prove non-use.
4. The [distribution policy](../../../.github/security-vendor-remediated.json) requires 101 LF-normalized files, including every installed file under /app/app, the psycopg ctypes adapter and retained library sources. It also checks 13 exact binary or launcher paths, package versions and amd64. The former Chroma extension and removed Kubernetes and pybase64 modules are absent from this build. The new records replace the execution assumptions tied to the old vector client. Each candidate must satisfy the checks against its own image.

## Applicability by operation

- **Pattern matching.** For CVE-2018-20796, CVE-2019-9192 and CVE-2026-145112 the relevant interfaces are glibc regular expression compilation and matching. The Agent's Python re patterns use CPython's engine. The dependency review includes PDFium and libpq. The library itself still exports these symbols. No application lookup or dependency call to those interfaces was identified.
- **File selection and loading.** For CVE-2010-4756, the two application glob sites use Python pathlib with a fixed Markdown suffix for knowledge and evaluation data. They do not accept a client pattern or use libc glob. For CVE-2019-1010023 the loader remains present. Index and upload operations consume records and document bytes. No request selects a shared library or executes ldd on an upload. The database client loads the installed libpq.
- **Storage.** For CVE-2021-45346, neither an uploaded SQLite database nor caller-provided SQL is a serving input. Retrieval, indexes and budget records now use the enrolled PostgreSQL database. The legacy SQLite export runs separately on trusted frozen clones and is excluded from the serving image. The SQLite library and Python wrapper are present.
- **Logs.** For CVE-2023-31437, CVE-2023-31438 and CVE-2023-31439 the service does not read, seal or verify system journals. The application's execution journal is business state. Container logging does not use journal files as a source of authority. The systemd source-package matches are constrained to the actual installed libsystemd0 and libudev1 versions.

The per-advisory Debian tracker links are in the policy. These findings are classified for the reviewed execution paths only. No upstream fix is claimed for these nine advisories.

## SQLite fixed versions, 2026-12-26

Grype 0.121.0 with the 06:18 UTC database reported 16 additional matches for
`libsqlite3-0` in the Linux amd64 build of d018d2f0fee032989427580f5d03d22719865548.
The local scan had 287 raw matches, including 100 high or critical. The hosted
scan reported 268 and 94 respectively. Both reported 16 blocking findings.
The hosted summary only exposes totals. It cannot establish individual IDs.

For each of CVE-2026-159445 through CVE-2026-159460 the
[Debian tracker](https://security-tracker.debian.org/tracker/source-package/sqlite3)
records the fix in 3.55.0-1. The [source and rebuild record](../../../backend/security/sqlite-backport/README.md)
identifies the Debian source, its packaging and the two additional patches.
The installed package is the project rebuild of that fixed revision. This
conclusion applies only to the verified library, not every Debian 13 package.

The [distribution policy](../../../.github/security-vendor-remediated.json)
lists the 16 advisory links individually. It requires the exact match and
installed package versions (3.55.0-1+trip1), Debian 13 amd64 and the previously
verified shared library digest. Keep all raw results and check each image
independently. This fixed-version assessment is separate from the execution
path review above.
