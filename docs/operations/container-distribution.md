# 应用镜像与源码材料

三个应用镜像的命名空间为 `ghcr.io/wangjinyangx/langchain-trip-planner-{agent,backend,frontend}`，平台 `linux/amd64`。v0.3.1 的制品、镜像清单和校验值见 [v0.3.1 Release](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.3.1)。PostgreSQL、Prometheus、Alertmanager、告警接收器和可选 Caddy 作为配套组件单独构建。

> v0.3.1 的 Agent 默认设置 `RES_OPTIONS=-no-aaaa`。请保留默认入口和[解析配置](native-runtime.md#agent-的-glibc-硬化)。已有环境先看 [v0.3.1 升级](#v031-升级)。

## 首次使用镜像

全新安装请按 [README 的配置步骤](../../README.md#1-获取发布源码并准备配置)检出对应标签并生成 `deploy/runtime/`。应用镜像不包含配置、账号、数据库、上传或向量索引。在项目根目录 `.env` 显式设置对应的 `TRIP_VERSION`，并按需填写浏览器地图 Key：

```dotenv
TRIP_VERSION=v0.3.1
AMAP_WEB_JS_KEY=替换为自己的高德Web端JS_API_Key
```

该 Key 会公开给浏览器。模型、Embedding 和服务端高德 Key 只能放在后端。v0.3.1 的预构建镜像和源码 Compose 在启动时通过 `runtime-config.js` 加载浏览器 Key，更新后重建前端容器即可。`frontend/.env` 仅供宿主 Vite 开发。v0.3.0 标签的源码 Compose 未传入该 Key。

原生 Linux 先按 README 准备三个持久目录及写入权限。然后执行 [2A 预构建应用镜像](../../README.md#2a-使用预构建应用镜像)中的命令，先构建 PostgreSQL，再拉取三个应用。已有环境直接查看[v0.3.1 升级说明](#v031-升级)。

### 从发布归档导入镜像

GHCR 拉取遇到镜像层传输错误时，可从 Release 下载 `application-images-v0.3.1.tar.gz` 和 `SHA256SUMS`。在下载目录运行以下命令，确认输出的 SHA-256 与校验文件中同名附件的值一致。

```powershell
Get-FileHash ./application-images-v0.3.1.tar.gz -Algorithm SHA256
```

校验通过后导入归档，再回到项目根目录继续启动。全新四服务安装仍需先构建 PostgreSQL。沿用 [README 第 2A 节](../../README.md#2a-使用预构建应用镜像)的 `$imageCompose` 参数，跳过 `pull` 并执行 `docker compose @imageCompose up -d --no-build --pull never --wait`。

```powershell
docker image load --input ./application-images-v0.3.1.tar.gz
# v0.3.1 离线归档仍使用发布时的名称。为已核验并导入的三个镜像添加新名称。
foreach ($service in 'agent','backend','frontend') {
    docker image tag "ghcr.io/w205614/langchain-trip-planner-${service}:v0.3.1" "ghcr.io/wangjinyangx/langchain-trip-planner-${service}:v0.3.1"
}
```

## 许可、来源和替换

项目原创代码采用 MIT。每个应用镜像附带 `/licenses/`：项目许可、第三方通知、Python 包安装时提供的许可材料、Java JAR 内的 LICENSE/NOTICE，以及前端生产依赖的原始通知。原有系统版权文件及 Python 安装目录中的许可不删除。镜像标签中的 `org.opencontainers.image.revision` 记录发布来源，`io.tripplanner.application.revision` 记录被推广的应用层原来源；历史发布有复用已验收层的情况。当前封装要求三份输入镜像均标明本次发布提交。构建命令通过 `--build-arg VCS_REF=<实际源码SHA>` 传入来源。

每个版本的 Release 同时提供 `container-sources-vX.Y.Z.zip`、`container-manifest.json` 和 `SHA256SUMS`。源码包按实际镜像盘点，包含 Debian/Ubuntu 源包、Alpine 精确构建提交的 APKBUILD 与校验后的源文件、Python 及 Java 运行时来源、Python 源码及不可变官方来源链接、Maven 源码 JAR、锁定的 npm 源包，以及本项目原生回补的补丁、版权和重建脚本。ONNX Runtime 的 MIT 核心提供固定提交入口与完整上游通知，其捆绑的 MPL Eigen 源码按该提交配方的校验值单独提供。源包内部另有文件摘要清单。下载后先核对外层 SHA-256，再核对内部清单。

glibc、libstdc++ 和 util-linux 的项目修改见源码包 `project/backend/security/native-backports/`，原始源包在 `debian/`。按其中脚本准备构建依赖、将对应源包放入 `/build` 并解包，再按脚本应用补丁与构建；基础镜像和版本锁保留在对应 Tag。Alpine 使用附带的 APKBUILD 和官方 `abuild fetch verify` 流程。Maven、Python 和 npm 源文件保留各自原始许可，不被项目 MIT 重新授权。

使用者可以修改、重新构建和替换共享 LGPL 组件；本项目不增加阻止为这些修改调试的限制。这里说明当前分发材料和获取入口，不把 SBOM 或漏洞扫描视为许可授权，也不对所有第三方内容作法律保证。

个别 npm 上游归档只在原始 `package.json` 声明 MIT，未附单独许可文件；材料保留其原始作者和发布声明，并随附标准 MIT 许可正文，不补造版权主体或年份。Java 依赖映射以匹配该 POM 的 CycloneDX 为基础，再逐个核对候选镜像的内嵌 JAR。OR-Tools 捆绑库按该版本上游构建配方提供源仓库提交和补丁；这些材料不声称逐字节重现上游 wheel。

对未附独立许可文件的 Java 依赖，镜像随附校验过的上游 POM、原始源码文件头、许可声明及对应的许可全文。Logback 的 EPL/LGPL 双许可、LatencyUtils 的 CC0 和 reactive-streams 的 MIT-0 保留各自声明。

## 维护发布

从干净的发布检出收集材料。项目重建输入按 Git 跟踪清单选取，补充许可和封装前核对文件集合。请为每次候选使用空的独立输出目录，避免混入旧材料。三套应用包都已在 GHCR 建立，推广前须能完整读取各自的版本列表。任何包不可读、目标标签已存在或仅部分上传成功时，停止推广，逐项对照候选清单与仓库记录，禁止覆盖已有标签。

1. 从最终干净源码构建候选，运行必要的业务、浏览器和安全检查。为本次收集创建空目录，避免上次下载或本机材料混入。先以 `docker image save --output <审计归档> <Agent镜像> <Java镜像> <前端镜像>` 导出三个未封装的实际输入；通过 `python tools/release/container_sources.py --image-archive <审计归档> ...` 盘点实际依赖并收集来源。工具核对归档配置、全部有序层和解压层摘要，并收集各历史层 APK 或 dpkg 数据库所指向的来源；最终层中被替换或移除的组件也在分发材料范围内。该归档产生于许可封装之前，不依赖下一步 seal 的输出。随后运行 `python tools/release/container_license_supplements.py --sources <收集目录> --bundle <输出目录>/container-sources-vX.Y.Z.zip`，补齐三个 wheel 的原始通知及原生 Rust 源码锁对应的来源和许可。收集步骤不传 `--version`，由补齐步骤生成最终 ZIP 和完整摘要清单，避免将初步归档当作最终附件。补齐工具随源码和分发材料提供；下载不完整、摘要不符或来源缺失时停止发布。
2. 在待发布源码里更新 README 的当前 Release 链接、检出命令和 `TRIP_VERSION`。在工作区外用 UTF-8 Markdown 准备 Release 正文，包含相同版本的完整启动命令。运行 `python tools/release/container_release.py --version vX.Y.Z check-version --notes <Release正文.md>`，校验两个文档及 Compose 解析的三个应用镜像。使用同一正文运行 `python tools/release/container_release.py --version vX.Y.Z seal --notes <Release正文.md> ...`，再次校验、添加许可层并导出候选。以 Git 跟踪清单核对项目材料，按收集记录核对下载、生成的许可、运行时来源和源码锁。校验最终 ZIP 的全部成员和摘要，逐镜像对照 `/licenses`。对最终候选补验实际启动和流程，记录摘要。
3. 在最终提交上运行版本校验。新建标签、草稿和上传前分别查全远端标签、Release（包括草稿）、附件和 GHCR 版本，查询异常或已有包返回异常空页时停止。最终提交的 CI 和 Security gates 全部通过后创建对应 Tag，使用已校验的正文创建草稿 Release，并上传候选镜像归档、源码材料、manifest 和校验文件。若草稿正文变更，发布前用变更后的正文再校验一次。对应源码先于 GHCR 镜像公开可取。
4. 手动运行 `Publish validated application images`，填写该版本。工作流核对同一 SHA 的两条检查、Tag、正式 Release、附件摘要，以及该提交的 README、线上 Release 正文和 Compose 镜像版本，加载和推广同一镜像，不重新构建、不覆盖已有版本、不部署生产。若只完成了部分镜像，先核对全部目标。每次写入前复查该包，同名标签仅在远端摘要、候选配置、层及来源一致时复用，遇冲突停止。发布窗口内不要从其他客户端并发推送同一版本。下载公开附件只需 `contents: read`，工作流不获得仓库内容写权限。
5. 按公开发布范围设置新建 GHCR 包可见性，匿名拉取并核对 registry 摘要和许可入口；完成实际使用者验收后更新本机日常环境。

Packages 列表读取、指定版本读取、推送及公开可见性分别验收。403 或列表为空不能代替这些结果。发布后的事实和限制写入该批次交付记录，历史失败日志保留。

## v0.3.1 镜像摘要

以下为 [GHCR 发布与匿名获取验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49278513976)核对过的 `linux/amd64` 镜像。固定版本时，把完整引用填入对应服务的 `image` 字段。

| Compose 服务 | GHCR 镜像引用 |
| --- | --- |
| `agent` | `ghcr.io/wangjinyangx/langchain-trip-planner-agent@sha256:4d47baea2f33b5324773f21ce4eb8f7931ced23f9ef9e57fd9c6c342466b5800` |
| `backend` | `ghcr.io/wangjinyangx/langchain-trip-planner-backend@sha256:892acb1cf43531fa464fb9ec8fbc9d98707d9ab07fcbed4afc0da7f166b13a50` |
| `frontend` | `ghcr.io/wangjinyangx/langchain-trip-planner-frontend@sha256:acbac50caf73443455b551be43d1b9ace48b5ca8b38bc9546d3dc53dcb6e8fc5` |

核对标签时，可用 `docker buildx imagetools inspect ghcr.io/wangjinyangx/langchain-trip-planner-agent:v0.3.1` 查看顶层 `Digest`，另外两个服务替换镜像名即可。该值应与表中 `@` 后的摘要一致。[发布清单](https://github.com/WangJinyangX/langchain-trip-planner/releases/download/v0.3.1/container-manifest.json)中的 `images.<服务名>.config_digest` 对应镜像配置对象，不能填入上述引用。核对配置时给命令加上 `--raw`，读取返回 JSON 的 `config.digest`。

## v0.3.1 升级

从 v0.3.0 升级前，按[备份与隔离恢复流程](final-planning.md#备份迁移与回退)验证可恢复性，保存原镜像摘要、私有配置和挂载信息。四服务保留原项目名及数据目录。七服务另存私有 Compose、监控配置和监控数据卷。数据库仍为 Flyway V23，Java 和前端应用代码未变。

1. 获取 v0.3.1 的配置脚本和 Compose 文件。仅更换镜像无需重新生成配置。确需[更新配置](openai-migration.md#已有环境更新配置)时，省略要保留的模型密钥行。空值会在覆盖已有非空密钥前触发错误。
2. 按原部署方式更新，保留数据库、监控、上传和索引。

   - **四服务预构建**　将项目根 `.env` 中的 `TRIP_VERSION` 改为 `v0.3.1`，先按[第 2A 节](../../README.md#2a-使用预构建应用镜像)更新旧 GHCR 地址，再沿用[第 2A 节](../../README.md#2a-使用预构建应用镜像)的 Compose 参数执行 `pull` 和 `up`。
   - **四服务源码**　用 v0.3.1 源码按[第 2B 节](../../README.md#2b-从源码构建)重新构建。
   - **七服务**　沿用原私有 Compose，按[上表](#v031-镜像摘要)替换三个应用的镜像引用并[重建对应容器](single-host.md#现有七服务部署操作)。

3. 检查服务就绪、Agent 的 `RES_OPTIONS=-no-aaaa`、历史行程和地图加载。源码部署也从项目根 `.env` 读取浏览器 Key。需要回退时恢复原配置和镜像摘要，保留数据卷。

## v0.3.0 升级

从 v0.2.5 升级时，先保存浏览器内尚未提交的编辑，并按[备份与隔离恢复流程](final-planning.md#备份迁移与回退)验证可恢复性。按 [v0.3.0 清单](https://github.com/WangJinyangX/langchain-trip-planner/releases/download/v0.3.0/container-manifest.json) 核对三个应用的镜像身份，按各自公开摘要切换 Agent、前端和 Java 后端。Java 应用代码未变，封装镜像带有本版发布信息。数据库仍为 Flyway V23。保留配套服务、数据卷、资料、索引和私有配置。启动后刷新页面，核对历史行程、助手三种模式、任务和原件下载。回退时恢复升级前的镜像摘要和配置，勿删除卷。

## 源码构建与历史输入

Agent 的 Debian 软件源由构建参数 `DEBIAN_MIRROR` 指定。默认沿用基础镜像的 `http://deb.debian.org`。遇到索引下载超时或 HTTP 429 时，可以从项目根目录选择同时提供 `/debian` 和 `/debian-security` 的镜像，例如 `docker compose build --build-arg DEBIAN_MIRROR=https://mirrors.ustc.edu.cn agent`。APT 继续使用基础镜像中的 Debian 密钥验证索引。

如果网络反复截断 Python 源码下载，可以先取得 `Python-3.13.18.tar.xz`，并将文件放在专用目录中。从项目根目录运行 `docker build --build-context cpython-source=<源码归档目录> ./backend` 时，构建会校验归档是否与 Dockerfile 中固定的发行版 SHA-256 一致。

使用[源码 Docker 路线](../../README.md#2b-从源码构建)时，前端若需刷新基础镜像和系统包缓存，可先执行 `docker compose build --pull --no-cache frontend`。重建结果可能与已发布镜像不同。

完整Git历史用于安全源绑定工具；配置生成器本身不需要Git。`tools/restore_historical_build_inputs.py` 默认只读验证12个已公开冻结的历史原件及现有目标，不会复制缺失目标。安全CI在真实Actions环境使用其CI专用开关；本地不要伪造 `GITHUB_ACTIONS`，也不存在 `--restore-local` 参数。

需要忠实保留发行物中的历史评估输入时，在独立的完整源码检出中执行下面的PowerShell块。它只复制不存在的目标，已有不同内容由第一轮校验明确拒绝；最后再次校验，不重新生成或改写旧评估。这些历史文件不是本次新的真实模型结果。

```powershell
$ErrorActionPreference = 'Stop'
python tools/restore_historical_build_inputs.py
if ($LASTEXITCODE -ne 0) { throw 'Historical sources failed verification' }
$manifest = Get-Content -LiteralPath 'docs/evidence/optimization-20261026/historical-build-inputs/manifest.json' -Raw | ConvertFrom-Json
foreach ($entry in $manifest.files) {
    if (-not (Test-Path -LiteralPath $entry.destination)) {
        New-Item -ItemType Directory -Path (Split-Path -Parent $entry.destination) -Force | Out-Null
        Copy-Item -LiteralPath $entry.source -Destination $entry.destination -ErrorAction Stop
    }
}
python tools/restore_historical_build_inputs.py
if ($LASTEXITCODE -ne 0) { throw 'Copied historical inputs failed verification' }
```


## 配套服务与已有环境

核心首次安装只有四服务。本地支持配方在 `deploy/images/`：

| 配方 | 构建上下文 | 实际边界 |
| --- | --- | --- |
| `postgres.Dockerfile` | `deploy/images` | PostgreSQL 17.12；核心Compose已接线，先 `build postgres` |
| `prometheus.Dockerfile` | `deploy/images` | Prometheus3.16.0，本地监控镜像 |
| `alertmanager.Dockerfile` | `deploy/images` | Alertmanager 0.35.1，本地监控镜像 |
| `alert-receiver.Dockerfile` | 仓库根目录 `.` | 独立stdlib接收器，UID1000、`/inbox/alerts.jsonl`、9088 |

例如前三者使用 `docker build --platform linux/amd64 --build-arg VCS_REF=<实际源码SHA> -f deploy/images/<配方> -t <本地名称> deploy/images`；receiver的context必须是仓库根。可选Caddy也有本地配方，不是第四个公开应用包，更不代表公网TLS已验收。

升级旧告警接收器时，先核对构建上下文、入口、UID、收件箱路径和持久挂载。早期版本使用完整 Agent 配方，切换到独立接收器后需要重新验证告警投递和读回。

现有七服务不运行首次生成器、不替换根目录四服务模板、不删卷。升级前保留业务库、上传、私有配置和监控/inbox恢复资料；使用已验收的同一不可变应用摘要。`start`／`restart`不会加载新env，配置确需变化时只重建受影响服务。恢复与原启停状态见[单机运行手册](single-host.md)。

## 单独复核已发布版本

[Anonymous published container consumer](../../.github/workflows/consume-published-containers.yml) 是只读手动工作流。在 `main` 选择它并提供版本（例如 `v0.3.1`）。工具与应用源码分别绑定工作流提交和版本标签。它会匿名校验附件、拉取三个不可变镜像并执行断网探测。整栈和真实供应商验收另行执行。请勿重跑发布流程验证已有版本。

## 历史版本

[旧版本升级步骤、镜像摘要及失败记录](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/operations/container-distribution.md#v025-升级)保存在固定提交中。查阅历史材料时，请同时核对对应的 [Release](https://github.com/WangJinyangX/langchain-trip-planner/releases) 和源码标签。
