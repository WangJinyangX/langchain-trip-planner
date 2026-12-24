# Alert receiver: Alpine package-manager update (2026-12-24)

The [reviewed baseline](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51022726977) at `140be52` and the [candidate](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51490430457) for PR head `a007d58` produced the same ten Python 3.13.18 scanner matches, including component version and severity. The existing rules correctly declined to classify the new image: the installed package manager no longer matched the [previous signed-package review](../security-v0.3.3/receiver-review.md).

## Evidence from the two actual builds

The table identifies the GitHub artifacts and their contents. It is not a release receipt.

| Item | Baseline | Candidate |
|---|---|---|
| GitHub artifact ZIP | `c33ae4d365a0612da3ddfcd534a89fe581d29ec9118c1b54ab8d77000fdea296` | `4ef19225bc38c825a2190553d32648753ebc439728e0a9084d67d4caa89c79ae` |
| Image ID | `sha256:b651aedc01ca220d4a993e58a47705b1bdaa6db8d6d0ef19533eff501f4c451c` | `sha256:ae18386169bf989fa1454864b1184ebd8fcf7e546c9b510618f1d1bef8253f9b` |
| Exported root filesystem | `e09cab773a3df3c56ee58410f13695e29d3bf3b2df3dbbc76f607adad207db8e` | `e1a07262173764933d12d7d19ae0f2d121d6339bcf878666f4aa4d472f8b9d66` |
| Distribution inventory | `237114ac403b1e26ad9e8d6ed8e9a4dccacf0f83844d9487ac9b0ea54cde84f7` | `2b1fcd69f72c507bae6c48701eba74b768fc4bc3260c78862277795aec825f83` |
| Scanner report | `2d49abdd43599f7ba140452fe8e3d375ed428aaa0b432d6aba939007e21e4d3a` | `349018fb8f01c4abb25a54eae479ccace57b84114924f3d26cbe49e3cc3147b9` |

Of 27 Alpine 3.24.4 packages, only `apk-tools` and `libapk` changed, from `3.0.14-r0` to `3.0.15-r0`. All per-package architectures were unchanged. The two cached Alpine indexes in each image and each of the two upstream packages were verified against the same Alpine signing key as the baseline (SHA-256 `207e4696d3c05f7cb05966aee557307151f1f00217af4143c1bcaf33b8df733f`). The signed package identity and data digest, signed index entry, installed package database, and exported ELF bytes agreed.

| Alpine x86_64 package | Official archive SHA-256 | Installed ELF SHA-256 |
|---|---|---|
| [apk-tools](https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/apk-tools-3.0.15-r0.apk) | `3619692824e3496ad65ac5b3a2032e686d96a5442d0f680b7ab298e0710ff4a4` | `a310a238b39fed22153a76e252f9e3ded5be1ed2c76993deaee0e670fef9ecd7` |
| [libapk](https://dl-cdn.alpinelinux.org/alpine/v3.24/main/x86_64/libapk-3.0.15-r0.apk) | `35e03a8e9f1e27679251efd7b43bd3256adc3cd930d778fbf87a440e39da23ae` | `5610467e4dee16fcdb24875e11bcfcab2ecc08e7623d8238e45d8c883df3d6b0` |

## Why the existing Python assessment still applies

Both root filesystems contained the same 2,926 entries with identical types, modes, numeric ownership and link targets. Nine file contents changed: the two package-manager binaries, package database, two index caches, package-operation log, two build checksum lists, and the account age field. No account data is included here. All 27 files in each inventory were checked against the export, resolving links to their targets; all 12 entries in each installed interpreter manifest matched. The interpreter, library and reviewed Python backport carriers were byte-identical between the two images. The receiver build recipe and the tracked Python backport sources had no Git differences between these two commits.

The four additional exact configurations retain the existing ten IDs, classifications, required interpreter files, package architectures, image configuration and build-source bindings. Only the two package-manager versions and their two installed ELF digests are replaced. These records do not accept other packages, images, unpatched Python builds or new findings. The original all-severity gate still applies to each fresh build; the scan in the candidate run above failed with the previous configuration.
