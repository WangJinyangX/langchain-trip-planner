# 第三方许可与分发说明

项目原创代码与已获授权的项目截图使用根目录 [MIT License](LICENSE)，版权人为 `Copyright (c) 2026 W205614`；下表明确列出的 LGPL 新增头文件和 C 回归文件按各自声明使用 LGPL-2.1-or-later。第三方代码、补丁、数据、商标和服务分别遵循各自条款，MIT 不替代其许可证。本次授权适用于包含该 LICENSE 的版本，不追溯授予此前提交或标签新的许可。

## 仓库直接保存的上游材料

| 路径或材料 | 来源与适用许可 |
|---|---|
| `business-backend/mvnw`、`business-backend/mvnw.cmd` | [Apache Maven Wrapper 3.4.0](https://github.com/apache/maven-wrapper/tree/maven-wrapper-3.4.0) 的 `only-script` 启动脚本，保留上游文件头，随源码提供 [Apache-2.0 全文](docs/licenses/Apache-2.0.txt) 和 [上游通知](docs/licenses/Maven-Wrapper-NOTICE.txt)。生成插件和 Maven 发行包不随这两个脚本分发。 |
| `contracts/openapi-3.1.schema.json` | OpenAPI Initiative 的 [2022-10-07 schema](https://spec.openapis.org/oas/3.1/schema/2022-10-07)，Copyright The Linux Foundation；原样保留，[Apache-2.0 全文](contracts/openapi-3.1.LICENSE)及校验说明见 [contracts/README.md](contracts/README.md) |
| `backend/security/native-backports/patches/glibc-19499-sourceware.patch`、`glibc-84243-trixie.patch` | GNU C Library，上游作者与 Free Software Foundation 版权声明保留；涉及的库代码和回归测试使用 LGPL-2.1-or-later。后者为本项目对上游补丁的适配，差异和日期见补丁头 |
| `backend/security/native-backports/patches/glibc-5435-trixie.patch` | GNU C Library 的 `resolv/ns_print.c`；该文件使用 ISC 许可，版权归 Internet Systems Consortium / Internet Software Consortium，不能概括为 LGPL |
| `backend/security/native-backports/patches/gcc-*.patch` | GCC / libstdc++，保留上游补丁作者和来源；相关代码使用 GPL-3.0-or-later，运行库文件另附 GCC Runtime Library Exception 3.1，回归测试保留上游许可 |
| `backend/security/native-backports/patches/util-*.patch` 中的 `libmount/src/*` | util-linux / libmount，LGPL-2.1-or-later；保留 Karel Zak、Christian Brauner 等原作者声明 |
| 上述 util-linux 补丁中的 `sys-utils/nsenter.c` | GPL-2.0-only；保留 Eric Biederman 版权声明 |
| 上述 util-linux 补丁中的 `sys-utils/unshare.c`、`sys-utils/mount.8.adoc` | GPL-2.0-or-later；保留原作者及手册版权声明 |
| 上述 util-linux 补丁中的 `include/fileutils.h`、`lib/fileutils.c` | 上游明确声明为 public domain，原声明保留 |
| 上述 util-linux 补丁中的 `term-utils/wall.c`、`term-utils/write.c` | 保留 University of California, Berkeley 的完整 BSD 版权、条件及免责条款 |
| `backend/security/native-backports/patches/glibc-*.patch` 及 `test-patches/` | 新回补继续遵循 GNU C Library 原文件条款；DNS 打印等历史源文件保留原 ISC/BSD 声明，库与新增上游回归保留其原 LGPL 声明。完整原始源码、逐文件版权、补丁和测试适配一并保留，不统一改为项目 MIT |
| `backend/security/glibc-hardening/tls-guard.patch`、`stack-randomization.patch`、`arena-randomization.patch` | GNU C Library 的下游实验改动，相关 NPTL、malloc 库代码及所带回归沿用 LGPL-2.1-or-later。TLS guard 保留 Adhemerval Zanella 的 [2026 RFC](https://sourceware.org/pipermail/libc-alpha/2026-May/177104.html) 来源；arena 保留 Ismael Ripoll、Hector Marco-Gisbert 的 [2020 v2 提案](https://sourceware.org/pipermail/libc-alpha/2020-March/112127.html) 归属。下游适配不表示上游已合并或官方安全版本已发布 |
| `backend/security/glibc-hardening/stack-randomization.h`、`stack-randomization-regression.c` | 新增代码明确采用 LGPL-2.1-or-later，保留 `Copyright (C) 2026 W205614`；头文件以相同字节嵌入 stack 补丁，不受仓库默认 MIT 覆盖 |
| `backend/security/glibc-hardening/tls-guard-regression.c`、`arena-regression.c` | TLS 回归保留其上游衍生代码的 Free Software Foundation 版权及 LGPL-2.1-or-later；arena 回归文件明确使用 LGPL-2.1-or-later。各文件声明分别保留 |
| `backend/security/cpython-backports/` | CPython 3.13.18 及所列 Python 官方提交；源码归档随附 [CPython 3.13.18 完整上游 LICENSE](docs/licenses/CPython-3.13.18-LICENSE.txt)（[官方 v3.13.18 原文](https://github.com/python/cpython/blob/v3.13.18/LICENSE)），保留完整许可链、PSF 及历史贡献者声明。对应源码材料包含固定的原始发行源码、[安全回补清单](backend/security/cpython-backports/README.md)中列出的补丁和保留的 POP3 上游原补丁及构建说明 |
| `backend/security/openssl-backport/`、`deploy/docker/openssl-backport/` | Debian 使用 OpenSSL 3.5.10，Alpine 使用 3.5.10_p20261230-r0，均采用 Apache-2.0，源码归档随附 [OpenSSL 3.5.10 同文许可](docs/licenses/OpenSSL-3.5.9-LICENSE.txt)（[官方 openssl-3.5.10 原文](https://github.com/openssl/openssl/blob/openssl-3.5.10/LICENSE.txt)）。Debian 与 Alpine 构建保留各自配方、版权和固定的上游源码。新增补丁保留来源和提案提交，对应源码材料同时提供补丁、配方及许可。见 [Debian 回补](backend/security/openssl-backport/README.md) 和 [Alpine 回补](deploy/docker/openssl-backport/README.md) |
| `backend/security/pam-backport/` | Linux-PAM 完整上游安全提交及 Debian 原配方。`pam_userdb.c` 保留 Cristian Gafton 的原 BSD 风格条款及 GPL 替代许可；其他文件按各自原声明处理，实际 Debian copyright 随包保留，不把整个 PAM 概括为单一许可 |
| `backend/security/dash-backport/` | 保留 dash 原始源码、Debian 全部补丁及逐文件版权/许可；本项目只修改已有 `fnmatch` 构建选项并记录下游版本，原 Debian copyright 随实际包保留 |
| `deploy/docker/busybox-backport/` | BusyBox 1.37.0、原 Alpine 配方及其补丁、Radoslav Kolev 的上游 wget 修复。BusyBox 和配方中的 `bbsuid.c` 使用 GPL-2.0-only，其他材料保留各自原声明、作者和条款。仓库携带的 `aports-busybox.tar.gz` 是固定摘要的完整原配方归档。对应源码保留原件、关闭 wget 自动 URL 认证和 FTP 的下游配置、补丁和构建安装脚本。下游包不代表新的 BusyBox 上游发行版 |
| [Alpine 3.24 Curl 8.24.0](deploy/docker/curl-maintenance/README.md) | Curl 原版软件遵循原始 curl 许可，保留原 COPYING、官方源、签名和公开验签证书；本项目独立维护本地 APK 配方。Alpine 官方配方仅作固定来源只读校验，不执行、不再分发；候选实际 ABI、功能与对应源需同时验收。 |

上游版权与逐文件声明保存在 [NATIVE-NOTICES.txt](docs/licenses/NATIVE-NOTICES.txt)，包括 ISC、public domain 和 Berkeley BSD 原文。其他适用许可全文：[LGPL-2.1](docs/licenses/LGPL-2.1.txt)、[GPL-2.0](docs/licenses/GPL-2.0.txt)、[GPL-3.0](docs/licenses/GPL-3.0.txt)、[GCC Runtime Library Exception 3.1](docs/licenses/GCC-exception-3.1.txt)。补丁的来源提交、变更说明和固定摘要见 [native-backports/README.md](backend/security/native-backports/README.md)、`patches.sha256`、`sources.sha256` 及构建脚本；添加通知不改变补丁字节。

实验 glibc 的对应源码材料还须包含原始 `glibc_2.41.orig.tar.xz`、Debian 的 `.dsc` 与 `.debian.tar.xz`（摘要见 `native-backports/sources.sha256`）、全部成熟回补，以及完整 [glibc-hardening 目录](backend/security/glibc-hardening/)、实际 Dockerfile 和构建/测试脚本。源码收集器递归保留这些目录，因此后续加入的检查入口和回归也随同收集；它们不全部改为 LGPL，脚本和文档仍按各自声明及项目默认许可处理。最终源码 ZIP 中这些项目材料位于 `project/`，原始发行源码位于 `debian/`，`manifest.json` 记录获取地址及摘要，`SHA256SUMS` 覆盖打包文件。已发布制品的具体下载入口以相应 Release 和镜像内 `/licenses/SOURCE-ACCESS.txt` 为准；实验实现和本段说明不表示候选镜像已经发布或通过最终组合验证。

This product includes software developed by the University of California, Berkeley and its contributors.

## 安装依赖与 PDF 渲染

Python、Java 和前端依赖由各自的依赖管理器安装，版本依据 `backend/requirements-lock.txt`、`business-backend/pom.xml` 和 `frontend/package-lock.json`。它们不因项目采用 MIT 而改变许可。运行依赖中包括 MPL 等非 MIT 许可，分发时须保留所用版本随包提供的许可证和通知；不能只复制本项目 LICENSE。

容器分发另按实际候选核对其系统包和 wheel/JAR/浏览器依赖；包括 OR-Tools 内的 Coin-OR/Eigen 等捆绑库、NumPy 的上游通知和 GCC Runtime Library Exception，以及 cryptography 实际链接的 OpenSSL。个别 npm 包只提供原始 MIT 声明时，保留发布元数据并附标准正文，不把项目自己的版权行移用于第三方。具体来源、源码和通知由对应 Release 的材料清单列出。

当前收集器为 Expressly 6.0.0 同时保存上游 `LICENSE.md` 和 [`NOTICE.md`](https://github.com/eclipse-ee4j/expressly/blob/28cb234b8df944c3e5fe4df0808a2ac78bb191f6/NOTICE.md)。对 OR-Tools 9.15.6755，收集器从已安装的 wheel 单独提取 `LICENSE`，并与[对应源码的许可原文](https://github.com/google/or-tools/blob/551ad10d94835c99e5e1e684500d3db398c0e345/LICENSE)核对摘要。

前端官方 NGINX 包与 Alpine aports 包分别记录来源。NGINX 核心、GeoIP、image-filter、XSLT 和 njs 保留实际安装的版权声明及官方固定 `pkg-oss` 配方；njs 所带 QuickJS 另保留其 MIT 声明。ACME 模块使用 Apache-2.0，Rust 依赖分别保留自己的许可、通知与锁定来源，不能按 APK 元数据中的通用 BSD 标签概括整个模块。源码材料保留这些官方源码、构建材料及 ACME `Cargo.lock` 对应的 registry 源档；系统共享库中适用 copyleft 的组件继续提供其 Alpine 对应源码，不将官方 NGINX 包伪记为 aports 提交，也不声称重现了上游发布平台的逐字节构建。

OCI 镜像后续层移除或升级文件，不会删除较早层中实际分发的原始字节。源码收集因此同时读取候选归档中每个应用基础层的 APK 或 dpkg 数据库，按实际包版本及 aports 提交或准确 Debian 源版本保留原配方、摘要绑定的完整输入和适用通知；例如 Temurin 基础层中后来移除的 GNU coreutils、GnuPG 及其库，不能因最终 APK 数据库已无这些包而省略对应材料。不同 Debian 更新版本分别收集，项目 `+trip` 回补另保留其准确原始版本与补丁。`manifest.json` 的历史层记录与 `runtime-provenance/` 中的原始数据库保留此映射；未知来源或不匹配的层摘要会阻断收集。

Agent 使用 [Pillow 13.0.0](https://pypi.org/project/pillow/13.0.0/)，按[上游提交 f1d7ae1](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08)回移 ImageMath 修复并重建 `_imagingmath` 扩展。PIL 和 Pillow 的代码沿用 [MIT-CMU 原始版权及许可声明](backend/security/pillow-backport/LICENSE)。对应源码包在 `python/` 保留原始发行源码，在 `project/backend/security/pillow-backport/` 保留回移源码、构建工具和许可。wheel 捆绑的其他组件仍按各自条款分发，保留随包通知。

当前 PDF 渲染使用 [pypdfium2 5.15.0](https://pypi.org/project/pypdfium2/5.15.0/)。绑定提供 Apache-2.0 / BSD-3-Clause 许可选项，PDFium 及其捆绑组件适用各自条款，详见 [pypdfium2 上游许可说明](https://pypdfium2-team.github.io/pypdfium2/readme.html#licensing)。安装时保留官方 wheel 内的许可证和第三方声明；再次分发 wheel、容器或其他二进制前，应核对实际安装包的许可文件，不能把所有捆绑组件统称为 BSD 或 MIT。

此前使用 PyMuPDF 的历史版本仍需按 [Artifex 的 AGPL / 商业双许可](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)单独核对，不因当前替换依赖而自动改变历史版本的许可或免除既有义务。

## Agent PostgreSQL / pgvector 运行与历史转换

新 Agent 运行依赖使用官方 [psycopg 3.3.10](https://pypi.org/project/psycopg/3.3.10/) 纯 Python wheel（LGPL-3.0-only；官方同版源码和原 LICENSE.txt），与实际 Debian 系统 libpq 共享库配合，不能把 libpq 或其系统来源认作 wheel 内容。Python [pgvector 0.5.1](https://pypi.org/project/pgvector/0.5.1/) 保留 MIT 原版权与官方 wheel/source 的原许可证。真实分发以实际 Linux 镜像和安装材料核对为准；允许依法修改、替换相关 LGPL 组件，不施加额外限制。

PostgreSQL 17.12 和 pgvector 服务器扩展 1.0.0 保留各自原 PostgreSQL 许可与版权。对应源码必须包含官方固定服务器发行源码、官方基底对应包装和入口脚本、实际历史层软件源、扩展的准确上游源码、构建配置和原许可证。Gosu 1.20 保留 Apache-2.0 原许可；关联 Go 工具链、模块及原通知分别按原条款保存。包装和工具链的实际版本、源档、独立固定签验及 ELF/build metadata 必须与对应 OCI 一致，不从 Dockerfile 字样猜测最终内容。

历史 Chroma、ONNX 等不再作为新正常 Agent 运行依赖，原已分发版本的对应源码和通知继续保留。旧数据离线转换需要使用相应旧版本环境和其原许可；本项目不会仅因新运行镜像不含旧工具而将其历史来源、权限或必要转换源代码删除。新完整四角色制品只有实际来源、原许可、全层材料和全部强制检查均通过，才有资格正式发布。

## 源码发布与镜像

Java 构建阶段使用 [Apache Maven 3.10.3](https://maven.apache.org/docs/3.10.3/release-notes.html) 的原始发行包，保留其中的 LICENSE、NOTICE 和各库许可文件。构建工具及插件单独核查，应用 JAR 的运行依赖见发布清单。

`v0.1.0` 至 `v0.1.2` 的 GitHub Release 只发布项目源码。`v0.1.3` 新增三个应用容器的分发流程；实际发布结果以对应 Release 的制品与校验清单为准，获取和许可材料见[应用镜像与源码材料](docs/operations/container-distribution.md)。Dockerfile 下载的第三方源代码和基底镜像仍受各自许可约束；本项目的构建脚本不授予额外分发权。

[PostgreSQL 来源材料](tools/release/postgres/)中的公开回执、上游配方、签名与 Gosu 依赖元数据用于核对官方镜像及其构建来源。source-receipts.zip 保留上游 LICENSE 文件，各文件的出处及校验值见[来源采集工具](tools/release/container_sources.py)。构建与分发时仍须提供经核验的实际对应源码与许可。

Prometheus 和 Alertmanager 的镜像构建保留各自上游 `LICENSE`、`NOTICE`，Caddy 使用官方基础镜像及本仓库重新构建并回补的 Go 二进制。Agent 中回补的 glibc、libstdc++、util-linux、PAM 与 dash 保留发行版版权文件；CPython 和 BusyBox 的原源码、补丁、构建说明及运行时来源记录纳入对应源码收集。公开分发镜像或其他二进制前，须针对实际产物准备所需的许可、通知、对应源码及修改与重建材料，并完成该产物的核验；来源缺失的制品不发布。本文件记录已检查的来源和适用边界，不代表对所有第三方材料的法律保证。

高德地图、景点图片和模型 API 的使用还受供应商服务条款约束，项目 MIT 不授予地图或景点图片的再分发许可。演示知识库中的价格、线路为示例；上传者须对其上传和共享材料拥有相应权利。
