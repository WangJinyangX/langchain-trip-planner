# Alert receiver APK review, 2026-12-22

The [baseline run](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/50711525315)
at `13f7489` and the [new run](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51022726977)
at `140be52` each reported the same ten Python 3.13.18 findings. The
[previous review](../security-20261220/runtime-review.md) applied to the baseline.
The new run blocked all ten because its installed APK versions and bytes changed.

## Inputs

SHA-256 values below identify the two `security-runtime-image-alert-receiver` artifacts
and their contents. The image ID is the inventory ID used as the Grype input.

| Input | Baseline | New run |
|---|---|---|
| GitHub ZIP | `7bddcfa7e166e6a7db082df92fca0a054f129526046135761baa91f8513e4249` | `c33ae4d365a0612da3ddfcd534a89fe581d29ec9118c1b54ab8d77000fdea296` |
| Image ID | `b86e45816cd28712c1fae065f87da54f5ab3c62dbc8432a11dd5dddeeedc404f` | `b651aedc01ca220d4a993e58a47705b1bdaa6db8d6d0ef19533eff501f4c451c` |
| Rootfs tar | `d797187a17ef3f6162ad8a26150c3207f91052dbee0e2a6520b103f28d2672fb` | `e09cab773a3df3c56ee58410f13695e29d3bf3b2df3dbbc76f607adad207db8e` |
| Inventory | `75a31a2f03276fd44ef25bc7d0368a3cbf2869de5c70fd9ac4f10e2166ee7f9e` | `237114ac403b1e26ad9e8d6ed8e9a4dccacf0f83844d9487ac9b0ea54cde84f7` |
| Raw scan | `a300137b4fe6cb73e4a58f29f4e6fc58da5c9bcf21434bb56e61c610a0023eec` | `2d49abdd43599f7ba140452fe8e3d375ed428aaa0b432d6aba939007e21e4d3a` |

## Signed package comparison

Only `apk-tools` and `libapk` changed version among 27 Alpine 3.24.4 packages,
both from `3.0.13-r0` to `3.0.14-r0`. All per-package architectures match.
The two images carry the same signing key at
`/etc/apk/keys/alpine-devel@lists.alpinelinux.org-6165ee59.rsa.pub`
(SHA-256 `207e4696d3c05f7cb05966aee557307151f1f00217af4143c1bcaf33b8df733f`).
Both cached indexes in each image passed signature verification. The main index
entries matched the installed package checksums, names, versions and architectures.

For each new archive, the image key verified the APK v2 RSA signature over
the compressed control stream. The signed `.PKGINFO` name, version, architecture
and SHA-256 `datahash` matched the expected package and compressed data stream.
Each archive had one regular file. Its bytes matched the exported ELF exactly.

| Alpine x86_64 archive | Archive SHA-256 | Installed ELF | ELF SHA-256 |
|---|---|---|---|
| [apk-tools](https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/apk-tools-3.0.14-r0.apk) | `738b11065040b457ec675c3fdcbf0769dd1fd1ca783babbbe804da0f50e6e72d` | `/sbin/apk` | `6e1dd519341fbc5492c67dc54d2599b28846a8c6d790f42f7c821b6a793d9900` |
| [libapk](https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/libapk-3.0.14-r0.apk) | `17123fc5c1314a8071644e5bb3a2a13b6a5002f615fd9776963a5f78721cd1cc` | `/usr/lib/libapk.so.3.0.0` | `cb73a6e2128fd24358c26d1a59c1776120283ffe03add8122f9d9950395689f4` |

## Scope of the decision

The two exports have the same 2,926 paths, types, links, modes and numeric
owners. Nine files differ in content. Besides the two ELFs, these are the
installed database, two signed index caches, the APK log (times and version),
the account aging date in `/etc/shadow` and two copies of the BusyBox package
checksum list. The CPython build stage inherits that list from the BusyBox
stage. Five locally built packages have archive-size changes in the database,
with unchanged installed file contents.

Both exports reproduce all 27 inventory file hashes, the recorded ELF paths
and the 12 checksums in the CPython installed-file manifest. The receiver,
HTTP client, other patched modules and OpenSSL files are byte-identical.
Both scanned amd64 image configurations use `python /app/receiver.py`,
no default command and user `1000:1000`.

The four additional binary assessments bind the new exact APK pair and ELF
hashes to the same ten reviewed Python IDs. They preserve the prior versions,
classifications and runtime predicates. The policy accepts no new risk.
Every subsequent image still requires a fresh scan and exact evidence match.
