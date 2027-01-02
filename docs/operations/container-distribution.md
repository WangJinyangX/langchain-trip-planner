# 应用镜像与源码材料

四个核心镜像的命名空间为 `ghcr.io/wangjinyangx/langchain-trip-planner-{agent,backend,frontend,postgres}`，平台 `linux/amd64`。Prometheus、Alertmanager、告警接收器和可选 Caddy 作为配套组件单独构建。

四个核心配方的外部基础镜像使用摘要固定。Java 的 Maven/JDK、前端的 Node 和 PostgreSQL 中构建 gosu 的 Go 属于构建环境。Agent 的原生包构建脚本使用 Debian 的系统 Python 3，应用运行时由独立的 Python 3.13 镜像提供。复核时从同次构建记录确认目标平台、实际材料及复制到成品的文件。镜像清单中的 `base_id` 对应补充许可前的应用镜像，不能据此判断各个构建阶段的安全检查结果。

Java、前端、gosu、pgvector、Prometheus、Alertmanager 和 Caddy 在使用各自的 Alpine 构建工具前先执行 `apk upgrade --no-cache`。监控与边缘配方也按摘要选择 Go 和运行基底。包仓库可能更新，复核时分别保留原始镜像和安装后阶段的包清单、全级别扫描结果及实际来源。Go 编译产物还要核对构建阶段的 `go version -m`。SQLite 和原生包的构建阶段采用同一 Debian 基底，分别安装依赖。SQLite 更新后仍须通过编译器、补丁、动态库和软件包的摘要校验。

Java 构建阶段使用 Temurin JDK 21.0.13.1+2。无系统包的 `maven-inputs` 阶段只下载按 SHA-256 固定的 Maven 3.10.3 ZIP。用 JDK 解包并保留原始库和许可证。复验时分别检查归档、构建器、Maven 插件、应用 JAR 和本地 Wrapper。gosu 编译阶段采用 Go 1.27.5，源码归档须与最终二进制的工具链版本匹配。

若网络在传输 GCC 或 LLVM 包时中断，可在构建 PostgreSQL 时用 `--build-context pgvector-apk=<main目录>` 提供同一 Alpine 分支的官方 `main` 仓库快照。目录下的 `x86_64/` 应包含原始签名索引和编译依赖的完整包集。检测到该子目录时，只有安装 pgvector 编译依赖的事务改为离线并沿用镜像内的签名信任。缺包或索引校验失败会终止安装。默认空上下文仍使用上游仓库。该选项不替代基础镜像更新、SHA 校验、编译和运行时验证。

前端容器和 Linux x64 CI 共用 `frontend/Dockerfile` 的 `esbuild-security` 阶段。它按 `frontend/build/esbuild.go.mod`、`esbuild.go.sum` 重编与 npm 锁一致的 CLI。CI 在两处使用 `npm ci --ignore-scripts`，用重编文件替换平台包内的二进制，再比对版本并执行一次转换。浏览器安装仍由 Playwright 显式完成。升级 Vite 或 esbuild 时，一并复核 npm 锁、Go 模块、`go version -m` 和静态产物。该 CLI 不进入 Nginx 运行镜像，开发机直接运行 `npm ci` 仍使用 npm 提供的平台包。

PostgreSQL 原始镜像层中的 gosu 1.20 使用 `golang.org/x/sys v0.1.0`。上游签名回执仅覆盖该原始二进制。项目在同一源码上使用 `deploy/docker/gosu.go.mod` 和 `gosu.go.sum` 重建，采用 `x/sys v0.50.0`。收集时分别校验两套模块与实际 ELF，保留两版模块源码、元数据、LICENSE 和 PATENTS。Alertmanager 的 `go-smtp v0.25.1` 用于邮件测试，运行镜像的依赖以编译结果为准。

前端容器构建时先将 Node 镜像随附的 npm 10.9.9 替换为官方 npm 12.2.3。`frontend/Dockerfile` 固定该 CLI、五个 npm 依赖包和 Debian 的 node-tar 二进制包摘要。`frontend/build/prepare-npm.cjs` 只更新 CLI 自带的依赖，禁用项目初始化命令并移除其提示库。Debian 回补版本为 `7.5.24+~4.0.1-2`，模块版本仍显示 `7.5.24`，复核扫描结果时需比对补丁与实际文件。

应用依赖仍由 `npm ci` 按锁文件安装。Vite 使用的 esbuild 0.25.10 官方 Linux x64 二进制由 Go 1.23.12 编译。容器改用相同版本源码，按 `frontend/build/esbuild.go.mod` 和 `esbuild.go.sum` 使用 Go 1.27.5 重编。在安装前设置 `ESBUILD_BINARY_PATH`，安装后在同一层核对版本、替换平台包中的二进制并执行一次转换。宿主机直接安装 npm 包仍使用上游二进制。运行镜像只从 Node 阶段复制静态构建产物。

下列命令适用于 [v0.5.0](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.5.0) 的四份附件与四个 GHCR 镜像。发布前继续使用 [v0.4.2 分发说明](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.2/docs/operations/container-distribution.md)。

从 v0.4.2 更新请读 [v0.5.0 升级与回退](#v050-升级与回退)。从 v0.4.1 或 v0.4.0 更新请先看 [v0.4.2 的说明](#v042-升级与回退)。从 v0.3.3 更新请读 [v0.4.0 升级与回退](#v040-升级与回退)；更早版本先看 [v0.3.3 的兼容性说明](#v033-升级与回退)和 [v0.3.1 升级](#v031-升级)。

## 首次使用镜像

全新安装请按 [README 的配置步骤](../../README.md#1-获取发布源码并准备配置)检出对应标签并生成 `deploy/runtime/`。应用镜像不包含配置、账号、数据库、上传或向量索引。在项目根目录 `.env` 显式设置对应的 `TRIP_VERSION`，并按需填写浏览器地图 Key：

```dotenv
TRIP_VERSION=v0.5.0
AMAP_WEB_JS_KEY=
```

浏览器 Key 可留空，填写后会公开给浏览器。模型、Embedding 和服务端高德 Key 只能放在后端。自 v0.3.1 起，预构建镜像和源码 Compose 在启动时通过 `runtime-config.js` 加载浏览器 Key，更新后重建前端容器即可。`frontend/.env` 仅供宿主 Vite 开发。v0.3.0 标签的源码 Compose 未传入该 Key。

原生 Linux 先按 README 准备三个持久目录及写入权限。然后执行 [2A 预构建应用镜像](../../README.md#2a-使用预构建应用镜像)中的命令，拉取全部四个核心镜像，先启动 PostgreSQL 与 Java，再明确初始化新 Agent 数据库。根目录的 `compose.yaml` 必须排在 `deploy/compose/images.yml` 前面。

## 核对镜像与附件

从 [v0.5.0 Release](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.5.0) 获取 `SHA256SUMS`，用 `Get-FileHash -Algorithm SHA256` 核对下载的 `container-manifest.json`、应用归档和 `container-sources-v0.5.0.zip`。清单的 `source` 应与发布标签指向的提交一致。使用 GHCR 时，逐一核对 `images.<服务名>.tag` 与下列信息。

```powershell
$image = 'ghcr.io/wangjinyangx/langchain-trip-planner-agent:v0.5.0'
docker buildx imagetools inspect $image
docker buildx imagetools inspect --raw $image
docker image inspect $image
```

将示例中的 `agent` 分别换为 `backend` 、`frontend` 和 `postgres`。固定镜像时用仓库名加 `@sha256:…`，摘要取自远端顶层 `Digest`。原始清单中的 `config.digest` 对应发布清单的 `config_digest`，用途不同。拉取或导入后，核对本地镜像的 `RootFS.Layers` 与清单中的有序 `layers`，以及 `org.opencontainers.image.revision` 与 `source`。不一致时停止升级。

核对 v0.5.0 时请以本版发布清单和 GHCR 实际摘要为准，不要混用下列历史引用。

历史版本的 [正式推广与匿名消费者验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52246576520) 和本机匿名拉取核实的 Linux/amd64 不可变镜像引用如下，适用且仅适用于 v0.4.1：

```text
ghcr.io/wangjinyangx/langchain-trip-planner-postgres@sha256:860ba4887c69b6c7fcff691827ac71101ad586615e9a0b9e00f9b469b9d2fe35
ghcr.io/wangjinyangx/langchain-trip-planner-backend@sha256:6a0caff57c9135de5595c6b2ed18aa10878614118b58d5c5e5521989d9d7760b
ghcr.io/wangjinyangx/langchain-trip-planner-agent@sha256:bd9c61d9be8e87bcd73716c865c0c031e5450107e5bfd9d5b49843ae0ddf8612
ghcr.io/wangjinyangx/langchain-trip-planner-frontend@sha256:dd8fe6eaf4408cbcb866d81f10ade6abe14f7a3119797bc9a998683f06a7cd68
```

若采用逐镜像固定摘要，使用额外的本地 Compose 覆盖文件设置四个服务的完整 `image:` 引用；一次性 `agent-storage-provision` 也须使用同一个 Agent 摘要（仅新库初始化）。不要将摘要写进 `TRIP_VERSION`，该变量仍是版本标签。逐一比对目标版本的发布清单和对应的 GHCR 镜像。若配置摘要、源码提交或有序层不一致，停止切换并核对下载来源。上表只用于核对 v0.4.1。

### 从发布归档导入镜像

GHCR 拉取失败时，在下载目录将下列输出与 `SHA256SUMS` 同名项比对。

```powershell
Get-FileHash ./application-images-v0.5.0.tar.gz -Algorithm SHA256
```

确认完全一致后导入镜像。

```powershell
docker image load --input ./application-images-v0.5.0.tar.gz
```

核对导入的四个核心镜像后回到项目根目录。按 [README 第 2A 节](../../README.md#2a-使用预构建应用镜像)准备 `$imageCompose`，跳过 `pull`，仍须按全新初始化或已验证旧数据迁移流程先建立 Agent 数据库，禁止不核对数据集直接启动旧部署。

## 许可、来源和替换

项目原创代码采用 [MIT](../../LICENSE)。第三方材料适用各自条款，参见[第三方通知](../../THIRD_PARTY_NOTICES.md)。每个应用镜像附带 `/licenses/`：项目许可、第三方通知、Python 包安装时提供的许可材料、Java JAR 内的 LICENSE/NOTICE，以及前端生产依赖的原始通知。原有系统版权文件及 Python 安装目录中的许可不删除。镜像标签中的 `org.opencontainers.image.revision` 记录发布来源，`io.tripplanner.application.revision` 记录被推广的应用层原来源；历史发布有复用已验收层的情况。当前封装要求四份输入镜像均标明本次发布提交。构建命令通过 `--build-arg VCS_REF=<实际源码SHA>` 传入来源。

每个版本的 Release 同时提供 `container-sources-vX.Y.Z.zip`、`container-manifest.json` 和 `SHA256SUMS`。源码包按实际镜像盘点，包含 Debian/Ubuntu 源包、Alpine 精确构建提交的 APKBUILD 与校验后的源文件、Python 及 Java 运行时来源、Python 源码及不可变官方来源链接、Maven 源码 JAR、锁定的 npm 源包，以及本项目原生回补的补丁、版权和重建脚本。历史 Chroma/ONNX 制品继续保有相应 MIT/MPL 来源与原通知。当前精确 `pgvector-agent-v1` profile 按实际新制品盘点 Python 锁、系统 libpq、PostgreSQL 官方完整服务器与配方、Gosu 实际工具链与模块、pgvector 扩展及所有实际 OCI layer 的来源。没有合法对应来源不得封装为完整制品。源包内部另有文件摘要清单。下载后先核对外层 SHA-256，再核对内部清单。

glibc、libstdc++ 和 util-linux 的项目修改见源码包 `project/backend/security/native-backports/`，原始源包在 `debian/`。按其中脚本准备构建依赖、将对应源包放入 `/build` 并解包，再按脚本应用补丁与构建；基础镜像和版本锁保留在对应 Tag。Alpine 使用附带的 APKBUILD 和官方 `abuild fetch verify` 流程。Maven、Python 和 npm 源文件保留各自原始许可，不被项目 MIT 重新授权。

使用者可以修改、重新构建和替换共享 LGPL 组件；本项目不增加阻止为这些修改调试的限制。这里说明当前分发材料和获取入口，不把 SBOM 或漏洞扫描视为许可授权，也不对所有第三方内容作法律保证。

个别 npm 上游归档只在原始 `package.json` 声明 MIT，未附单独许可文件；材料保留其原始作者和发布声明，并随附标准 MIT 许可正文，不补造版权主体或年份。Java 依赖映射以匹配该 POM 的 CycloneDX 为基础，再逐个核对候选镜像的内嵌 JAR。OR-Tools 捆绑库按该版本上游构建配方提供源仓库提交和补丁；这些材料不声称逐字节重现上游 wheel。

对未附独立许可文件的 Java 依赖，镜像随附校验过的上游 POM、原始源码文件头、许可声明及对应的许可全文。Logback 的 EPL/LGPL 双许可、LatencyUtils 的 CC0 和 reactive-streams 的 MIT-0 保留各自声明。

## 维护发布

自 v0.4.0 起发布四个核心镜像，含 PostgreSQL。发布窗口内应避免其他客户端并发推送同一版本。写入远端前，分页查全标签、Release（含草稿）、附件和各包版本。遇到查询异常、已有包返回异常空页或同名内容冲突时停止，保留原件。

1. **准备版本。** 通过 PR 更新 README 的当前 Release 链接、检出命令和 `TRIP_VERSION`。在工作区外准备 UTF-8 Markdown 发布正文，包含相同版本的完整启动命令。合并后核对 `main` 的 CI 和 Security gates 均已通过。检出该提交，确保工作区干净，运行 `python tools/release/container_release.py --version vX.Y.Z check-version --profile pgvector-agent-v1 --notes <Release正文.md>`。后续构建和封装都使用同一提交。
2. **构建并收集来源。** 为四个核心镜像传入该提交的完整 `VCS_REF`，从各自的 Dockerfile 构建，完成业务、浏览器和安全检查。用 `docker image save --output <审计归档> <Agent镜像> <Java镜像> <前端镜像> <PostgreSQL镜像>` 保存未封装的四个实际输入。以下示例使用同一组镜像引用，收集目录必须为空。请替换镜像名、版本和输入输出路径，逐条执行并核对退出码。

   ```powershell
   New-Item -ItemType Directory ../pg-inputs
   python -m tools.release.postgres.prepare ../pg-inputs
   $images = @('--agent', 'trip-agent:candidate', '--backend', 'trip-backend:candidate', '--frontend', 'trip-frontend:candidate', '--postgres', 'trip-postgres:candidate')
   git -c core.autocrlf=false archive --format=zip --output=../canonical-git-source.zip HEAD
   python tools/release/container_sources.py --profile pgvector-agent-v1 --prepare-current-core --postgres-source-evidence ../pg-inputs/postgres-evidence --canonical-git-archive ../canonical-git-source.zip --gosu-signature-receipt tools/release/postgres/gosu-signature.json --approved-gosu-signature-sha256 $approvedSignature --current-gosu-go-source ../pg-inputs/go1.27.5.src.tar.gz @images --image-archive ../inputs.tar --output ../sources
   python tools/release/container_license_supplements.py --sources ../sources --candidate-dossier ../candidate-dossier.json --bundle ../container-sources-vX.Y.Z.zip
   python tools/release/container_release.py --version vX.Y.Z seal --profile pgvector-agent-v1 --notes ../notes.md @images --sources ../sources --output ../sealed
   ```

   从干净的仓库根目录执行。准备命令校验 32 个已固定的公开材料，另取 Docker 官方 PostgreSQL 的两个层和五个上游文件，并校验 Go 工具链源码。重试时复用同一专用目录，已有文件须与原始长度和摘要一致。v0.4.1 实际使用的固定来源工具与配方材料见 [本版对应构建工具](https://github.com/WangJinyangX/langchain-trip-planner/tree/build-tools/v0.4.1/.github/v041) 及 Release 正文的「复用本版构建与封装工具」附录；应用标签指向 `9bd29819`，工具标签另指向实际控制提交 `a0c8489f`，按附录核对七个工具原字节。此第二标签不是应用版本，不替换主线应用源码、原采集参数或发布校验条件。遇到不匹配应先核对来源，禁止替换预期摘要。成功封装并核验来源包后可回收工作目录和输入归档。

   仓库中的 Gosu 签名回执是构建输入，签收审批独立于仓库内容。运行前将独立验签回执的已审 SHA-256 赋给 `$approvedSignature`。核对 PostgreSQL 镜像内 Gosu 的实际工具链、源码和证书。保留候选材料的独立审批记录。发布时由仓库所有者手动填写 `approved_source_dossier_sha256` 和 `approved_release_checksums_sha256`，分别对应已审的 `candidate-dossier.json` 和最终 `SHA256SUMS`。工作流在推送前匿名下载源码包并与已审核的附件比对，推送后另行核对公开下载和四个镜像。

   收集器按 Git 跟踪清单选取项目材料，核对归档配置、全部有序层和解压层摘要。历史层的 APK 或 dpkg 数据库中已被替换或移除的组件也在收集范围内。收集步骤不传 `--version`。由许可补充步骤补齐 wheel 通知、Rust 源码锁对应的来源和许可，并生成最终 ZIP 与完整摘要清单。下载不完整、摘要不符或来源缺失时停止。
   对当前 PostgreSQL 17.12 官方基础镜像，`.postgresql-rundeps` 是由官方 Dockerfile 创建的无文件虚拟包。主线采集器将它保留在最终与历史清单中，逐层核对首次出现的层、原始记录、官方配方以及 22 个依赖的实际提供者。来源包的 `runtime-provenance/postgres/rundeps-*.json` 分别记录最终状态和相关层。依赖 `nss_wrapper` 的对应配方位于 Alpine 的 [community 目录](https://github.com/alpinelinux/aports/tree/44ce39a091100c59a3bd90df6c0312d302be3171/community/nss_wrapper)，采集时核对该提交的 `APKBUILD`、补丁和上游源码摘要。换基础镜像需重新审核来源，不能直接沿用这些身份或跳过缺少 aports 提交的包。

3. **验证封装结果。** 按清单核对最终 ZIP 全部成员的类型和摘要，逐镜像核对 `/licenses`、来源、配置和有序层。对封装后的镜像再验启动、业务、浏览器、恢复和安全检查。生成 `SHA256SUMS`，覆盖镜像归档、源码 ZIP 和 `container-manifest.json`，另存校验文件本身的摘要。
4. **创建正式发布。** 复查最终提交和版本占用情况。创建指向该提交的 Tag，使用已校验的正文创建草稿 Release，上传上述四份文件。逐项复核名称、大小和摘要。正文变动后重新运行版本校验。确认 Tag、草稿、正文和附件一致后发布正式版，使对应源码先于 GHCR 镜像公开可取。
5. **推广并核验。** 手动运行 `Publish validated application images`。工作流的 `ref` 选版本标签，`version` 输入同一标签。工作流复核主线检查、标签、正式 Release、四附件和文档版本，直接加载已验证的镜像。若只完成部分上传，恢复时先核对全部目标，每次写入前复查该包。仅在远端摘要、候选配置、层及来源一致时复用同名镜像。工作流没有仓库内容写权限，不部署生产。完成匿名下载、拉取和实际安装验证后，再升级日常环境。

仅在首次创建 PostgreSQL 包时，仓库所有者须在 GitHub Packages 的全部可见性清单中确认该包尚不存在。选择 `v0.4.0` 标签并在 `approved_initial_postgres` 填入 `ghcr.io/wangjinyangx/langchain-trip-planner-postgres:v0.4.0`。工作流先核对三个已有包，再在创建前复查新包。只有首次运行且两次指定包元数据查询都返回 404 时才执行创建。随后读取版本并拉取校验，确认无误后才推送其他镜像。

如果推送后回读失败，空回执无法证明远端没有写入。重新核对全部可见性清单、版本和镜像身份。已有该包时，重新手动发起并留空 `approved_initial_postgres`。其余版本也始终留空。新包须单独确认公开可见，并通过匿名拉取验证。

Packages 列表读取、指定版本读取、推送及公开可见性分别验收。403 或列表为空不能代替这些结果。发布后的事实和限制写入该批次交付记录，历史失败日志保留。

## v0.5.0 升级与回退

从 v0.4.2 升级沿用 Java 业务库和 Agent 索引库的现有 PostgreSQL 结构。v0.5.0 的源码构建目标使用 [SQLite 运行库](../../backend/security/sqlite-backport/README.md) `3.55.0-1+trip3`，包括 FTS3、FTS5、R-Tree、JSON、生成列及表访问的上游回补；实际安装版本及文件摘要以正式制品验收与发布清单为准。此次源码变更不要求迁移数据库。保留原项目名、配置引用、角色、卷、上传目录和数据集身份。已有数据请跳过首次初始化。保留原嵌入模型、维度与索引，避免无关的重建和外部调用。

1. 先记录旧镜像摘要、启动状态、账号权限和未完成任务。暂停新请求，等在途写入结束后停下所有写入服务，按照[单机手册](single-host.md)在同一静止点备份两库、配置和挂载目录。隔离恢复时禁用真实通知与外部写入，核对行程版本、预约、附件、索引、待处理任务与用量账本。
2. 按上文核对四个镜像与附件。先在恢复副本中使用相同的配置结构和隔离凭据验证升级。如果演练后日常环境恢复过写入，切换前须再次停写，核对新静止点并验证对应的备份和恢复。日常切换时保留原有编排。预构建用户将 `TRIP_VERSION` 更新到 `v0.5.0`，若用本地覆盖文件固定镜像，请同步替换四个镜像摘要。七服务部署另保留监控和告警接收器配置与卷。先核验本地镜像和编排选用的引用。沿用原 `docker compose` 项目名和全部 `-f` 参数，执行 `up -d --no-build --pull never --wait postgres backend`。确认两项就绪后，用相同参数执行 `up -d --no-build --pull never --wait agent frontend`。按原配置启动配套服务。逐项核对运行容器实际使用的镜像与已验证的镜像一致。`start` 只启动原有容器，无法切换镜像。
3. 检查旧行程是否可读，在合成行程上执行单日改排。预览阶段原件保持不变，确认只写入一次。核对锁定项、范围外日期、任务与用量归属，重启后再核对持久数据并恢复原有启停状态。旧行程缺少营业或路线事实时，重新获取事实后再确认。
4. 遇到异常先停写并保存故障现场。若已有新增写入，先保留新增记录。差异未核清前禁止覆盖恢复。切回原有整组镜像和配置，必要时成套恢复同一静止点的数据。回退时核验旧镜像并按第 2 步分批更新容器，跳过首次初始化，核对运行镜像、权限、数据与重启持久性。验证后恢复原有启停状态。回退将重新引入旧版原生库风险。校验通过前保留恢复材料，避免重发已提交的外部请求。

## v0.4.2 升级与回退

本版回移 [Pillow ImageMath 修复](../../backend/security/pillow-backport/README.md)，保留上游版本号。图片验证与 PDF 转图的接口、数据库结构、向量与费用账本均无变化。

1. 从 v0.4.1 或 v0.4.0 升级前停止写入，按[单机手册](single-host.md)备份并验证恢复点，记录原项目名、镜像摘要、运行配置、挂载和现有数据量。
2. 核对同一发布的四个镜像与附件，保留原有配置、卷、数据集身份与上传目录。切换版本标签或对应摘要后沿用原项目启动顺序，已有库跳过初始化、导入和重建索引。宿主开发环境重新执行安装器，直接安装原锁无法取得回移。
3. 核查就绪状态、历史、上传与索引，按回移说明复验原生扩展。异常时停止写入，切回已记录的整组镜像和配置，复核数据一致性。回退到 v0.4.1 会恢复未回移的原生扩展。

## v0.4.1 升级与回退

v0.4.1 修复了行程切换后旧请求仍会覆盖内容或清除当前提案的问题。本版同时修复可信不同餐次候选的保留与公开知识引用索引身份，不更换向量模型或增加外发。Java 和 Agent 沿用 v0.4.0 的双库结构、索引和嵌入身份，无需转换向量。更早版本先按下节完成存储迁移。

1. 停止新任务和其他写入，按[单机部署手册](single-host.md)取得同一静止点的双库、配置和上传备份。保留原编排、镜像摘要及挂载。在独立网络和新卷上验证恢复，检查历史行程、检索、删除水位和预算，再演练回退。
2. 按[核对镜像与附件](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/docs/operations/container-distribution.md#核对镜像与附件)确认 v0.4.1 的四个镜像来自同一发布。使用已有项目名、数据卷和配置。预构建用户更新 `TRIP_VERSION` 或对应的固定摘要，保留原有覆盖文件。先启动 PostgreSQL 与 Java，确认就绪后启动其余服务。已有数据集跳过首次初始化。
3. 刷新浏览器，重新打开历史行程。用测试账号生成改排提案，切换窗口后核对预览内容、原行程编号和确认状态。确认后重开原行程，检查版本、计划和检索。
4. 如需回退，先停写并另存升级后的变更。在隔离环境恢复原四镜像、原配置与同一备份点的数据。核对新增写入、业务记录和检索后再切回。不要用旧备份直接覆盖现有卷。

## v0.4.0 升级与回退

此架构包含独立 Agent PostgreSQL/pgvector 数据库。必须先在独立恢复环境验证旧索引、删除版本、原账本、Java 业务数据及全部真实恢复；不能沿用旧版只替换三个镜像的升级方法，也不能直接对已有数据集运行全新初始化。参见 [Agent 存储迁移](agent-postgresql-storage.md)。回退窗口内保留实际升级源版本和对应数据的恢复材料。旧数据读回、业务与重启验收通过并确认不再需要回退后，清退独立演练副本，保留必要核验摘要、恢复工具及常规备份。未通过完整正式门禁的候选不能用于日常升级。

## v0.3.3 升级与回退

从 v0.3.2 升级时，三个应用镜像应一起更新。数据库迁移、卷布局、向量分块算法和嵌入身份约定未变。此次修正了[静态检索评测](agent-evaluation.md#静态知识检索)的标注和索引检查，无需为此重建已有知识或历史。仅评测环境需要与当前 Markdown 一致的静态索引。宿主开发时请用新的虚拟环境按[贡献指南](../../CONTRIBUTING.md)安装锁定依赖。

Agent 镜像中的 [SQLite 运行库](../../backend/security/sqlite-backport/README.md) 更新为 `3.55.0-1+trip1`，保留四项 FTS5 修复。此变更不要求升级 PostgreSQL。在隔离恢复副本中用新镜像检索旧 Chroma 资料，写入一条测试记录后重启复查。演练回退时先停写，用原镜像及其配套数据验证检索，避免两个版本同时打开同一索引。

本地监控和边缘代理的派生版本为 `security3`。使用同一提交的 Compose 配置重建 Alertmanager、Prometheus 和 Caddy。三者的 OTLP trace 导出模块使用 1.48.0，Caddy 的 metric 和 log 导出模块分别使用 1.48.0 和 0.24.0。核对 [OpenTelemetry 公告](https://github.com/advisories/GHSA-fjhj-hvgg-j937)时需区分旧版父模块和后续独立发布的 HTTP、gRPC 导出模块。保留扫描器原始记录，并以各个可执行文件实际链接的模块为准。

维护者运行隔离验证栈时，请用同一提交的编排和镜像。替身服务已移到 `backend/scripts/fixtures/`，旧验证镜像需要重建。时间窗评测改用 `python -m app.evals.time_window_benchmark`。当前备份工具写入 `Java/Flyway-v2`，恢复工具仍兼容 `Java/Flyway`。旧 Java 迁移专用验收脚本已退役。真实链路验收改用 [live_project_acceptance.py](scripts.md#真实供应商验证需独立授权可用凭据和调用预算)，旧批次证据保留。

从 v0.3.1 或更早版本升级时，先检查部署脚本是否仍指向旧编排和监控目录。已完成目录迁移的 v0.3.2 用户可直接按以下步骤操作。

### 更新步骤

先核对当前项目名、镜像摘要、端口、卷和绑定路径，记录服务的启停状态。准备可用的旧镜像和旧版部署文件，再更新检出。保持 Agent 的[默认 DNS 配置](native-runtime.md#agent-的-glibc-硬化)。

1. **停写并验证恢复。** 等待任务结束，按[备份与隔离恢复流程](final-planning.md#备份迁移与回退)保存 PostgreSQL、上传、Chroma、Agent 运行账本和私有配置。七服务还需保留监控配置、指标、告警状态和收件箱。使用独立卷和目录演练恢复，隔离外发通知及真实供应商调用。核对权限、数据集身份与业务数据，再切换原部署。
2. **核对配置。** 沿用原项目名、密钥、`DATASET_ID`、挂载和读写权限。保持 Embedding 模型、端点和维度不变，不重新登记或初始化已有索引。更换镜像无需运行首次配置生成器。确需同步配置时先核对[脚本覆盖范围](openai-migration.md#已有环境更新配置)。检查自定义脚本中的路径，生产与公开编排在 `deploy/compose/`，验证栈在 `deploy/compose/validation/`，边缘配置在 `deploy/edge/`。
3. **按原部署方式更新。**
   - 四服务预构建用户使用目标正式标签的文件，根目录 `.env` 中的 `TRIP_VERSION` 必须等于同一个标签。确认没有同名环境变量覆盖它。按 [README 第 2A 节](../../README.md#2a-使用预构建应用镜像)组合根编排和镜像配置，检查配置并拉取应用。核对配套 PostgreSQL 镜像和[应用来源](#核对镜像与附件)后用 `up -d --no-build --wait` 更新容器。
   - 四服务源码用户检出相同目标标签，按 [README 第 2B 节](../../README.md#2b-从源码构建)重建。两种路线都要在原数据路径运行，继续传入原有的项目名和覆盖参数。
   - 七服务用户保留原私有编排，替换三个应用的不可变镜像引用，核对配套镜像和[监控挂载迁移](single-host.md#现有七服务部署操作)。先更新并等待 `postgres` 和 `backend` 就绪，再更新 Agent、前端及受影响的监控服务。镜像、环境文件或挂载改变时必须重建相关容器。
4. **验证并保留回退能力。** 核对实际镜像、服务就绪、登录、历史行程、上传与检索，再停止和启动复查持久化。七服务另查抓取目标和告警收件箱。恢复原启停状态。若升级失败，停止写入并保留现场。确认数据兼容后才可恢复旧配置和旧镜像。若数据已不兼容，先隔离验证整套升级前恢复点，核对切换后的新增数据再决定回退，避免丢失新写入。

## v0.3.1 镜像摘要

以下为 [GHCR 发布与匿名获取验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49278513976)核对过的 `linux/amd64` 镜像。固定版本时，把完整引用填入对应服务的 `image` 字段。

| Compose 服务 | GHCR 镜像引用 |
| --- | --- |
| `agent` | `ghcr.io/wangjinyangx/langchain-trip-planner-agent@sha256:4d47baea2f33b5324773f21ce4eb8f7931ced23f9ef9e57fd9c6c342466b5800` |
| `backend` | `ghcr.io/wangjinyangx/langchain-trip-planner-backend@sha256:892acb1cf43531fa464fb9ec8fbc9d98707d9ab07fcbed4afc0da7f166b13a50` |
| `frontend` | `ghcr.io/wangjinyangx/langchain-trip-planner-frontend@sha256:acbac50caf73443455b551be43d1b9ace48b5ca8b38bc9546d3dc53dcb6e8fc5` |

核对标签时，可用 `docker buildx imagetools inspect ghcr.io/wangjinyangx/langchain-trip-planner-agent:v0.3.1` 查看顶层 `Digest`，另外两个服务替换镜像名即可。该值应与表中 `@` 后的摘要一致。[发布清单](https://github.com/WangJinyangX/langchain-trip-planner/releases/download/v0.3.1/container-manifest.json)中的 `images.<服务名>.config_digest` 对应镜像配置对象，不能填入上述引用。核对配置时给命令加上 `--raw`，读取返回 JSON 的 `config.digest`。

## v0.3.1 升级

v0.3.1 标签的 Compose 和归档仍使用发布时的旧命名空间。仅使用该版时，参阅[旧标签配置](https://github.com/WangJinyangX/langchain-trip-planner/blob/ad275c4e57615bb43ed2d4eebf1d6806538ad2c8/README.md#2a-使用预构建应用镜像)与[旧归档导入步骤](https://github.com/WangJinyangX/langchain-trip-planner/blob/ad275c4e57615bb43ed2d4eebf1d6806538ad2c8/docs/operations/container-distribution.md#从发布归档导入镜像)。

从 v0.3.0 升级前，按[备份与隔离恢复流程](final-planning.md#备份迁移与回退)验证可恢复性，保存原镜像摘要、私有配置和挂载信息。四服务保留原项目名及数据目录。七服务另存私有 Compose、监控配置和监控数据卷。数据库仍为 Flyway V23，Java 和前端应用代码未变。

1. 获取 v0.3.1 的配置脚本和 Compose 文件。仅更换镜像无需重新生成配置。确需[更新配置](openai-migration.md#已有环境更新配置)时，省略要保留的模型密钥行。空值会在覆盖已有非空密钥前触发错误。
2. 按原部署方式更新，保留数据库、监控、上传和索引。

   - **四服务预构建**　使用 v0.3.1 的[对应配置与镜像启动命令](https://github.com/WangJinyangX/langchain-trip-planner/blob/ad275c4e57615bb43ed2d4eebf1d6806538ad2c8/README.md#2a-使用预构建应用镜像)。
   - **四服务源码**　用 v0.3.1 源码按[当时的第 2B 节](https://github.com/WangJinyangX/langchain-trip-planner/blob/ad275c4e57615bb43ed2d4eebf1d6806538ad2c8/README.md#2b-从源码构建)重新构建。

   - **七服务**　沿用原私有 Compose，按[上表](#v031-镜像摘要)替换三个应用的镜像引用并[重建对应容器](single-host.md#现有七服务部署操作)。

3. 检查服务就绪、Agent 的 `RES_OPTIONS=-no-aaaa`、历史行程和地图加载。源码部署也从项目根 `.env` 读取浏览器 Key。需要回退时恢复原配置和镜像摘要，保留数据卷。

## v0.3.0 升级

从 v0.2.5 升级时，先保存浏览器内尚未提交的编辑，并按[备份与隔离恢复流程](final-planning.md#备份迁移与回退)验证可恢复性。按 [v0.3.0 清单](https://github.com/WangJinyangX/langchain-trip-planner/releases/download/v0.3.0/container-manifest.json) 核对三个应用的镜像身份，按各自公开摘要切换 Agent、前端和 Java 后端。Java 应用代码未变，封装镜像带有本版发布信息。数据库仍为 Flyway V23。保留配套服务、数据卷、资料、索引和私有配置。启动后刷新页面，核对历史行程、助手三种模式、任务和原件下载。回退时恢复升级前的镜像摘要和配置，勿删除卷。

## 源码构建与历史输入

Agent 的 Debian 软件源由构建参数 `DEBIAN_MIRROR` 指定。默认沿用基础镜像的 `http://deb.debian.org`。遇到索引下载超时或 HTTP 429 时，可以从项目根目录选择同时提供 `/debian` 和 `/debian-security` 的镜像，例如 `docker compose build --build-arg DEBIAN_MIRROR=https://mirrors.ustc.edu.cn agent`。APT 继续使用基础镜像中的 Debian 密钥验证索引。

如果网络反复截断 Python 源码下载，可以先取得 `Python-3.13.18.tar.xz`，并将文件放在专用目录中。从项目根目录运行 `docker build --build-context cpython-source=<源码归档目录> ./backend` 时，构建会校验归档是否与 Dockerfile 中固定的发行版 SHA-256 一致。

使用[源码 Docker 路线](../../README.md#2b-从源码构建)时，前端若需刷新基础镜像和系统包缓存，可先执行 `docker compose build --pull --no-cache frontend`。重建结果可能与已发布镜像不同。

Agent 运行镜像保留服务程序、调用计量与实际运维脚本。评测用例、测试夹具、基准报告和开发入口留在源码侧。安全 CI 在实际镜像中逐项检查运维脚本与计量模块清单。使用同一版本的隔离编排，`image-tests` 只读挂载契约、测试及导出工具，验证镜像中的真实服务与配置实现。`tests` 还挂载源码侧维护和评测程序，供完整离线测试使用。评测输出应使用专用目录，勿将本机账本或报告加入镜像。

在带 v0.3.3 历史的完整 Git 检出中，可运行 `python tools/verify_historical_build_inputs.py`。它只读已发布提交中的 12 个原始 Git 对象，以冻结的清单和原审核哈希逐项核对，不写入运行目录、不生成新的模型结果。加 `--scope receiver` 可独立核验两份旧扫描摘要及其审核记录。当前源码包不包含完整 Git 历史；仅运行或构建不需要这项历史复核。

## 配套服务与已有环境

核心首次安装只有四服务。本地支持配方在 `deploy/docker/`：

| 配方 | 构建上下文 | 实际边界 |
| --- | --- | --- |
| `postgres.Dockerfile` | `deploy/docker` | PostgreSQL 17.12；核心Compose已接线，先 `build postgres` |
| `prometheus.Dockerfile` | `deploy/docker` | Prometheus3.16.0，本地监控镜像 |
| `alertmanager.Dockerfile` | `deploy/docker` | Alertmanager 0.35.1，本地监控镜像 |
| `alert-receiver.Dockerfile` | 仓库根目录 `.` | 独立stdlib接收器，UID1000、`/inbox/alerts.jsonl`、9088 |

例如前三者使用 `docker build --platform linux/amd64 --build-arg VCS_REF=<实际源码SHA> -f deploy/docker/<配方> -t <本地名称> deploy/docker`；receiver 的构建上下文必须是仓库根目录。Caddy 仅为可选本地配套，不属于四个公开镜像。公网 TLS 需另行验收。

升级旧告警接收器时，先核对构建上下文、入口、UID、收件箱路径和持久挂载。早期版本使用完整 Agent 配方，切换到独立接收器后需要重新验证告警投递和读回。

现有七服务不运行首次生成器、不替换根目录四服务模板、不删卷。升级前保留业务库、上传、私有配置和监控/inbox恢复资料；使用已验收的同一不可变应用摘要。`start`／`restart`不会加载新env，配置确需变化时只重建受影响服务。恢复与原启停状态见[单机运行手册](single-host.md)。

## 单独复核已发布版本

[Anonymous published container consumer](../../.github/workflows/consume-published-containers.yml) 是只读手动工作流。在 `main` 选择它并提供版本（例如 `v0.3.1`）。工具与应用源码分别绑定工作流提交和版本标签。它会匿名校验附件、按发布清单拉取不可变镜像并执行断网探测。旧版清单包含三个镜像，pgvector 版还包含 PostgreSQL。整栈和真实供应商验收另行执行。请勿重跑发布流程验证已有版本。

## 历史版本

[旧版本升级步骤、镜像摘要及失败记录](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/operations/container-distribution.md#v025-升级)保存在固定提交中。查阅历史材料时，请同时核对对应的 [Release](https://github.com/WangJinyangX/langchain-trip-planner/releases) 和源码标签。

## 单独构建前端和 Java 服务

从仓库根目录执行。Compose 会自动传入相同的附加构建上下文。单独构建时需要支持命名上下文的 BuildKit，前端和 Java 服务只从共享目录读取 BusyBox、OpenSSL 和 Curl 材料。

~~~sh
docker build --build-context trip-alpine=deploy/docker -f frontend/Dockerfile -t trip-web:local frontend
docker build --build-context trip-alpine=deploy/docker -f business-backend/Dockerfile -t trip-api:local business-backend
~~~
