# Agent package inventory after adding PostgreSQL

The [previous tool review](../security-20261224/agent-trip7-manifest-review.md) covered 87 Debian packages. A Linux amd64 Agent build from `239f15d7de56cef4b8194ccbe124f4d48b59ba61` has 88. Its Docker image ID is `sha256:a0488b226d78321eeda724c9e67658d1f989e0d25c48a1a7e95df554f9719005`. The only additional package is [libpq5 17.12-0+deb13u1+trip1](../../../backend/security/libpq/README.md). This comparison measures the build before the final upstream notice copy. The release image must pass the full gate separately.

The SHA-256 of `/var/lib/dpkg/status` is `c132338727b9ea2d35643bc7edf62982b28fe76d0cff4cee9d9312aba6cb991a`. Removing the libpq5 stanza, keeping byte order and paragraph delimiters intact, reproduces the previous database digest `b3408aedf7e955095ffeaebe97f536baf5ae4d870f4bf526c2864ce6aeb19850`.

The tool manifest SHA-256 is `6f138d16714bb36883468f6171652865bdfad418252176f51db2c7e5c7f2c77b`. Substituting only the previous database digest in its raw bytes reproduces the old digest `3e3151ddcffae211882da7eb067bfa60133871c8170e57f39caf35d3a8df36fc`. Both files are regular root-owned files with mode 0644. All seven library hashes agree with bytes from the stopped image export. The manifest records 52 tools, 50 fingerprints and 114 removed entries. An independent invocation of `scripts/restrict_runtime_tools.py --check` as the image user in a read-only container with networking disabled found zero remaining entries.

The 68 assessments bound to this manifest cover 72 package, version and advisory combinations. Their remaining conditions were checked against the actual image inventory. Their scopes and classifications are unchanged. This comparison makes no assessment of findings in the new package.
