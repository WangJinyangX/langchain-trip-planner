# Agent tool inventory after the trip7 package update

The [original all-severity scan](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51535063404/job/159270266530) measured 253 matches and **blocked 72**. No unresolved risk was accepted. The diagnostic measured the same immutable Linux/amd64 image without changing that decision. The CI checkout was `22dfc96c5e45cf8835ccb3671f924936f458fb0c` (tree `be1cfa86183978a5906aa32fb9eac6b13c2cddb9`). Its [implementation](https://github.com/WangJinyangX/langchain-trip-planner/blob/91f2a0d89182105cf7c78e324dd8af22ce9e3928/tools/security_manifest_attestation.py) is preserved at the checked commit; it is not needed at runtime.

| Evidence | SHA-256 |
| --- | --- |
| Scanned Agent image ID | `sha256:baf6bdd120ff586c4bdf05a2a59d16866da88b54ae1c6161ca04e0c99073d73b` |
| Diagnostic ZIP (artifact `17747918243`, 1,180 bytes) | `f1e8421059ab27f3cccdf04b8e92b6e1d1e2402b47e0609f4addfacab3f77964` |
| Sole member, `summary.json` | `cbd3215cbe1893b4f396d49ce4b2fec214f6e3752888c235bf47ab3041410801` |
| Original gate summary | `7fd755398f53f8e7ac7861a8e9521d0d5f0390eeb1d9abb0924850578611f2a0` |

### What changed in the package database?

The database has 87 package stanzas. Excluding only `libssl3t64`, `openssl` and `openssl-provider-legacy`, the remaining 84 stanzas are byte-identical to the database in the [previous scanned Agent build](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51481954565), including order and whitespace (SHA-256 `7b32bc75bcb19b20240259798e817faeb5c4cdd9117c59fdfd1553fc11378442`). The complete database changed from `4d4cc43173020d425fc33735a28486230a604be95cb8e3cc33644c606faf89e2` to `b3408aedf7e955095ffeaebe97f536baf5ae4d870f4bf526c2864ce6aeb19850`. Replacing version strings alone does not reproduce the new database.

For each changed stanza, the control fields were checked independently against the actual three project-built DEBs from the [verified source and offline installation](agent-trip7-package-review.json). The installation-only fields match the old package database: `Status` for all three, plus `Conffiles` for `openssl`. The installation-only field digest is `ae740ccbb75be153f22370ab6be122e45de07d612fa0cd9b44da5b9c3ed1d811` for `libssl3t64` and `openssl-provider-legacy`, and `7b786c35c696b1babfe2d7f6b64360c09464cdc6c15db016e0dbff274be101c6` for `openssl`. The field digest hashes the original value bytes (including continuations), then hashes the sorted field-name-to-digest JSON. These are measurements of the installed packages, not vendor signatures for a downstream rebuild.

| Package (`3.5.9-1~deb13u1+trip7`) | Control fields | Control-field digest | Installed stanza digest |
| --- | ---: | --- | --- |
| `libssl3t64` | 15 | `8466c11bac4f9427c990d093386c6b28610e798e59b5b9bcd0d5b71d9e09db59` | `b49458e8cc3ee91e6b65b37b2f06220486208031854d061168b983ac8851c4eb` |
| `openssl` | 12 | `eccf1061fff0923b888e357712eadddc6fde64019d68d10fbb2e3c134d1b7005` | `3cff46a68bd25c5bd6110b171ee82f09b1a9ae0813a7268c2102507a09d910a4` |
| `openssl-provider-legacy` | 14 | `05df3f23c286d8f70c01b197076cc19388f90a068d4c6fb8cbbe5f5c7ea26c1e` | `5034e7b4cf0f51bdadf468ac6b4febe2c0eec0667b7ec90682e4c89c5c47fad2` |

### Which assessments does this affect?

The tool manifest records the database digest. Its previous SHA-256 was `acf3301c74494c6af0a08b0013bc3d8b044d5246449037506152acc3ef8beee1`; the final image contains `3e3151ddcffae211882da7eb067bfa60133871c8170e57f39caf35d3a8df36fc`. Restoring only the old database digest reproduces the old manifest byte-for-byte. Both files are root-owned and mode 0644. The 52 restricted tools, 50 stored fingerprints, 114 removed entries, zero remaining entries and seven retained library hashes are unchanged.

Exactly 68 existing assessment rows referenced the old manifest. On the same image, all 72 affected package/version/advisory matches were unique: 70 component-absence checks and two build-configuration checks. All other required package identities, file hashes, missing paths and architecture conditions of those rows were checked against the original inventory. The other 160 rows and all matching scopes, classifications and release thresholds are unchanged. This review updates the exact evidence binding only. **It does not authorize release:** the regular all-severity scan of the final revision must still pass.
