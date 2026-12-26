# AI 旅行规划助手

给国内自由行做计划的单机应用。填入出行日期、预算、必去景点和固定预约，AI 帮你排出每天的路线。计划有变时，可以只调整某一天，先查看方案，确认后再更新原行程。

当前正式版本：以 [最新正式发布](https://github.com/WangJinyangX/langchain-trip-planner/releases/latest) 为准。本页的安装命令对应 [**v0.4.0 发布入口**](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.4.0) · [容器包](https://github.com/WangJinyangX?tab=packages&repo_name=langchain-trip-planner) · [镜像分发手册](docs/operations/container-distribution.md)。只有该入口列出四个附件、四个同版本 GHCR 镜像均可拉取时，才按下文安装；否则请使用最新已发布标签内的 README。

[界面预览](#界面预览) · [安装与启动](#选择启动方式) · [首次使用](#4-首次使用) · [架构与目录](#架构与目录) · [验收记录](docs/evidence/README.md)

> **已有部署**　先看 [Agent PostgreSQL 存储迁移](docs/operations/agent-postgresql-storage.md)。本次改变 Agent 的持久化架构。先验证独立恢复和旧数据完整转换，不能直接以空数据库替换原索引与账本。旧版本的回退必须使用完整旧版数据副本。

## 界面预览

### 杭州一日游 · v0.3.0 运行实拍

上午去湖滨公园，午饭后看千年银杏。地图上的 **1-1** 和 **1-2** 对应下方两张景点卡片，虚线只表示游览顺序。预算里的 ¥175 包含缺失票价的预留金额。

![杭州一日行程的高德地图、两个景点标记和预算明细](docs/screenshots/v0.3.0/hangzhou-map.png)

![湖滨公园和千年银杏的实景照片、地址、建议游览时长与预约提示](docs/screenshots/v0.3.0/hangzhou-attractions.png)

[查看这份行程的每日时间轴](docs/screenshots/v0.3.0/hangzhou-timeline.png) · [实拍来源与验收范围](docs/evidence/README.md#杭州一日游运行实拍)

这份行程由真实模型和高德服务生成，保存后重新登录读回。结果为 `degraded`，两处仅在备注中提到的首选地点未排入行程。营业时间、预约和部分接驳仍待核实。

### 创建行程与使用助手

首页可以直接选城市、填日期。确定要去的地点请填入 **必去景点**，只在备注里写“优先去”可能不会排入行程。

登录后，从 **我的行程** 继续问攻略或修改计划。**更多** 菜单里可以找到景点发现、行程广场、旅行资料研究、账号安全和退出入口。

![v0.3.0 桌面首页，展示热门目的地、日期、人数、预算和偏好设置](docs/screenshots/v0.3.0/home.png)

| 选择目的地 | 打开已保存的行程 | 指定一天改排 |
| :---: | :---: | :---: |
| ![手机首页的目的地和日期输入框](docs/screenshots/v0.3.0/mobile-home.png) | ![我的行程里的 AI 问答与改排入口](docs/screenshots/v0.3.0/my-trips.png) | ![助手的模式切换、日期选择和生成待确认方案按钮](docs/screenshots/v0.3.0/assistant.png) |

本节的首页、我的行程和助手截图来自浏览器测试，使用合成数据。首页演示关闭攻略检索的状态。[地图不可用时的结果页](docs/screenshots/v0.3.0/map-unavailable.png)仍可查看每日行程、编辑和导出。

## 怎样让助手改行程

在 **我的行程** 里找到已保存的行程，点击 **AI 问答与改排**，选择一种模式。

| 模式 | 可以这样用 | 接下来会发生什么 |
| --- | --- | --- |
| 自动识别 | 在两天的行程里说“别太累，想吃火锅” | 助手先追问日期。回复“第二天”后只为第二天创建改排任务。回复“取消”可以结束追问。 |
| 只问攻略 | “故宫博物院的具体地址是什么？” | 只查询当前行程和攻略资料，不创建改排任务。资料不足时会提示缺少依据。 |
| 指定改排 | 选中第 2 天，输入“多留点时间给故宫” | 以所选日期为准。点击 **生成待确认方案**，再到 **查看全部任务** 中查看结果。 |

自动识别采用有限的中文规则，遇到含糊表达可以手动选择模式。Agent 从地图查询景点和餐厅候选，模型生成草案，本地求解器核对时间窗口。想吃火锅时，助手会优先检索当天所在城市的相关餐厅，实际安排还取决于候选和可用时间。

出发前请复核标有**待核验**的营业时间、预约和接驳信息。行程建议不代表已预约，应用不提供真实预订或支付。

## 可以做什么

| 操作 | 实际能力 |
| --- | --- |
| 创建行程 | 按日期、人数、预算、景点偏好、每日时窗与固定预约整理候选，生成逐日安排和费用说明 |
| 继续调整 | 保存后在行程工作台修改需求、预览并确认改排；刷新或重新登录后继续查看历史记录 |
| 检查与分享 | 展示事实来源、时间轴和待核验项。支持只读分享、同行建议及 PNG、PDF、离线 HTML 导出 |
| 使用旅行资料 | 上传资料、审核事实、攻略问答和可选 RAG；PostgreSQL/pgvector 向量与关键词召回在本地，向量与图文解析依赖外部模型 |
| 管理个人数据 | 账号与权限、配额、反馈、数据导出及注销；邮件、S3、公网 HTTPS 需另配相应外部服务 |

**已发布验收 · v0.3.3**　主线 CI 4/4、安全检查 14/14 通过，正式四附件及三个应用镜像已验证匿名获取；完成四服务全新安装与七服务已有环境升级验收，包含真实模型、高德、规划改排、历史与分享流程。部分事实仍需核实；真实静态向量评测为独立 8 题，并非全部 40 题真实召回。

**历史验收 · v0.3.1**　三个应用镜像均通过匿名获取验证，封装后的 Agent 通过 20 个离线业务用例和 21 个故障场景。该版本没有重新调用真实模型或高德服务。上方杭州实拍和助手联调来自 v0.3.0。

[分版本验收与已知限制](docs/evidence/README.md) · [历次发布说明](https://github.com/WangJinyangX/langchain-trip-planner/releases)

## Agent 怎样安排行程

以首页创建带时间约束的行程为例，Java 接收需求并调度任务。[LangGraph 工作流](backend/app/agents/trip_planner_agent.py)并行查询景点、天气、酒店和餐厅。开启攻略检索后，Agent 还会结合景点查询相关资料。

```mermaid
flowchart TD
    A[日期、预算、必去景点与预约] --> B[Agent 通过高德 MCP 查询候选和天气]
    B --> C[模型根据候选编排每日草案]
    B -. 按需检索攻略 .-> D[本地知识库]
    D --> C
    C --> E[核验路线、求解时间窗口并标出待核验项]
    E --> F[查看时间轴和费用]
```

例如，预约限定了入场时间，求解器还要考虑上一站到场馆的路程和入场后的游览时长。缺少可靠依据时，结果会提示哪些内容需要自行核实。对已保存的行程发起改排时，所有者可以先比较差异，确认后才应用到原行程。[时间约束与改排规则](docs/operations/final-planning.md#输入方案与权限)

## 架构与目录

```mermaid
flowchart LR
    U[浏览器] --> F[Vue 前端 / Nginx]
    F --> J[Java 业务 API]
    J --> P[(PostgreSQL)]
    J --> A[Python / LangGraph Agent]
    J --> R[高德 Web 服务]
    A --> M[文本 / 视觉 / Embedding 模型]
    A --> T[高德 MCP]
    A --> C[(PostgreSQL / pgvector 独立数据库)]
    U -. 可选 JS Key .-> S[高德浏览器 SDK]
```

Java 管理账号、行程、任务、权限和业务数据；Agent 处理规划、时间求解、工具调用与资料检索。Agent 使用独立数据库保存 3072 维原向量、索引代次、删除版本、召回元数据及显式评测计量账本。运行账号只获得所需权限，不接收数据库管理或迁移凭据。外部模型和高德提供的数据仍受权限、额度、时效及覆盖范围约束。

| Compose 服务 | 目录 | 源码构建 | 职责 |
| --- | --- | --- | --- |
| `frontend` | [frontend/](frontend/) | [Dockerfile](frontend/Dockerfile) | 页面、行程工作台、导出与浏览器地图 |
| `backend` | [business-backend/](business-backend/) | [Dockerfile](business-backend/Dockerfile) | Java 业务服务、Flyway 迁移与任务调度 |
| `agent` | [backend/](backend/) | [Dockerfile](backend/Dockerfile) | Python Agent、LangGraph、高德工具和 RAG |
| `postgres` | [deploy/images/](deploy/images/) | [postgres.Dockerfile](deploy/images/postgres.Dockerfile) | 固定 PostgreSQL 17.12 + pgvector 1.0.0 镜像与独立业务、Agent 数据库 |

[接口契约](contracts/README.md)区分公开运营 API 与 Java 调用 Agent 的内部协议。[开发指南](AGENTS.md)介绍各模块的调用关系和测试入口。[脚本索引](docs/operations/scripts.md)列出服务脚本和仓库维护工具。

### 构建与编排索引

从仓库根目录运行 Compose。下表中每个文件对应一个 `-f` 参数，按从左到右的顺序传入。验证配置已在文件内引用所需的基础服务，单独传入即可。

| 用途 | 配置及顺序 |
| --- | --- |
| 本地四服务 | [docker-compose.yml](docker-compose.yml) 从源码构建。使用已发布应用时再叠加 [images.yml](deploy/compose/images.yml) |
| 新建单机环境 | [production.yml](deploy/compose/production.yml) 独立使用，可选 `--profile monitoring`。已有部署保留原编排和挂载 |
| 公开入口与外部数据库 | 在 production.yml 后追加 [public.yml](deploy/compose/public.yml)。[cloud-db.yml](deploy/compose/cloud-db.yml) 只覆盖原 Java 外部数据库配置。使用外部数据库前请查阅[双库部署限制](docs/operations/public-deployment.md) |
| 离线迁移与整栈回归 | [migration.yml](deploy/compose/validation/migration.yml) 验证迁移，[validation.yml](deploy/compose/validation/validation.yml) 包含监控与通知验证 |
| 开发和公开功能测试 | [public-validation.yml](deploy/compose/validation/public-validation.yml) 提供测试依赖，[public-e2e.yml](deploy/compose/validation/public-e2e.yml) 用于浏览器回归，[public-edge-validation.yml](deploy/compose/validation/public-edge-validation.yml) 用于代理和通知验证，其[专用配置](deploy/edge/validation/)与生产边缘入口放在一起 |

[配套镜像目录](deploy/images/)还提供 [Caddy](deploy/images/caddy.Dockerfile)、[Prometheus](deploy/images/prometheus.Dockerfile) 和 [Alertmanager](deploy/images/alertmanager.Dockerfile) 的构建文件。生产模板的告警接收器复用 Agent 构建上下文并指定[接收脚本](backend/scripts/operational_alert_receiver.py)。[独立接收器镜像](deploy/images/alert-receiver.Dockerfile)以仓库根目录为构建上下文，使用[专属排除规则](deploy/images/alert-receiver.Dockerfile.dockerignore)。

[开发与浏览器回归](CONTRIBUTING.md) · [Agent 评测](docs/operations/agent-evaluation.md) · [性能与可靠性](docs/operations/performance-reliability.md)

## 选择启动方式

以下命令在项目根目录使用 **PowerShell** 执行，面向**全新四服务安装**。已有七服务环境请查看[日常启动方式](docs/operations/single-host.md#现有七服务部署操作)和 [升级步骤](docs/operations/agent-postgresql-storage.md)。

| 路线 | 使用场景 | 实际构建范围 |
| --- | --- | --- |
| 预构建应用镜像 | 使用 Release 对应的四个核心镜像 | 拉取 Agent、Java、前端和固定 PostgreSQL |
| 源码 Docker 构建 | 修改应用或复查构建 | 从对应源码构建四个核心服务，包含原生安全回补 |
| 宿主源码开发 | 调试某个模块 | 见[贡献指南](CONTRIBUTING.md)，需要对应 Java、Python、Node 环境 |

发布目标为 **Linux/amd64**。Windows 可使用 Docker Desktop 的 Linux 容器模式。两条 Docker 路线都需要 Docker Compose、Git、用于配置生成的 Python 3.11+ 与 pip；无需在宿主安装 JDK 或 Node。源码冷构建还会下载编译工具和依赖，时间及资源需求明显高于拉取应用镜像。

### 1. 获取发布源码并准备配置

预构建镜像和源码构建都使用以下发布标签。已有检出请先核对版本和本地修改。

```powershell
git clone --branch v0.4.0 https://github.com/WangJinyangX/langchain-trip-planner.git
cd langchain-trip-planner
Copy-Item backend/.env.example backend/.env
python -m pip install -c backend/requirements-lock.txt python-dotenv
```

完整 clone 保留维护工具需要的历史对象，不加 `--depth`。GitHub 自动源码 ZIP 可以阅读源码，但不代替完整安全复核环境。

要生成真实行程，请在复制的 [后端配置模板](backend/.env.example) 中填写文本模型和两种服务端高德配置。请求会向供应商发送相关输入，可能产生费用。单机默认使用本地上传和普通注册，无需另配 S3、SMTP 或公网域名。

| 文件 / 变量 | 用途 |
| --- | --- |
| `backend/.env`：`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL_ID` | 后端文本模型；模板默认 `https://api.openai.com/v1` 与 `gpt-6.1-sol`，须具备对应模型权限 |
| `backend/.env`：`AMAP_REST_API_KEY` | Java 使用的高德 Web 服务 Key |
| `backend/.env`：`AMAP_MCP_API_KEY` | Agent 使用的高德 MCP Key；生成器映射为 Agent 的 `AMAP_API_KEY` |
| 项目根 `.env` 的 `AMAP_WEB_JS_KEY` | 2A 发布镜像和 2B 当前源码均在前端容器启动时加载，浏览器可见。宿主 Vite 开发单独使用 `frontend/.env` 中的 `VITE_AMAP_WEB_JS_KEY` |

`LLM_BASE_URL` 填 API 根路径，不附加 `/chat/completions`。模型、Embedding、服务端高德密钥只能放后端；浏览器 Key 类型不同，不能混用。

首次只体验行程规划，可将 `RAG_ENABLED=false`。开启 RAG 时模板使用 `text-embedding-3-large`／3072 维，视觉默认 `gpt-6.1-sol`；各自密钥留空时按模板继承后端模型密钥。已有向量数据切换模型、端点或维度前，先按[索引迁移手册](docs/operations/openai-migration.md)处理。

首次安装时，在项目根目录运行以下命令。已有部署请查阅[运行配置与生效方式](docs/operations/single-host.md#常用操作与配置更新)。

```powershell
python backend/scripts/prepare_java_deployment.py
$env:BUILD_REVISION = (git rev-parse HEAD).Trim()
```

生成器在私有 `deploy/runtime/` 下创建环境文件、Agent 运行和迁移 DSN，并随机生成数据库、JWT 和内部服务凭据。一次性初始化服务只读挂载已有的 `postgres.env`，在内存中建立管理连接。日常 Agent 只挂载运行 DSN。生成器拒绝覆盖已有目录。不要删除旧目录后重生成，也不要提交这些文件。默认普通部署不要改 `--output`，Compose 使用固定的 `deploy/runtime/` 路径。

首次在原生 Linux 上使用本文的四服务 Compose 时，请在启动前用 Linux shell 准备三个空的持久目录。Java 镜像使用 UID/GID `999:999`，Agent 镜像使用 `1000:1000`。这些命令用于全新目录，已有数据应沿用原挂载及权限。Windows Docker Desktop 按上面的 PowerShell 流程操作。

```bash
sudo install -d -m 0750 -o 999 -g 999 backend/data/knowledge_uploads
sudo install -d -m 0750 -o 1000 -g 1000 backend/data/chroma backend/data/agent-runtime
# 仅限 Linux 全新配置。宿主与容器 UID 不同时，用文件 ACL 单独授予读取权限。
if [ "$(id -u)" != 1000 ]; then
  setfacl -m u:1000:r-- deploy/runtime/postgres.env deploy/runtime/agent-db-{migration,runtime}.dsn deploy/runtime/agent-db-embedding.json
fi
```

在项目根新建 `.env`；已有文件只补充所需项，不覆盖其他配置：

```dotenv
TRIP_VERSION=v0.4.0
APP_PORT=8380
AMAP_WEB_JS_KEY=
```

`TRIP_VERSION` 仅用于 2A，须与发布标签一致。2B 可省略这一行。PowerShell 会话中的同名变量优先。浏览器 JS Key 可留空查看文本行程。需要地图时填写自己的 JS API Key。端口冲突时可改为 `APP_PORT=8381`，访问时也要使用新端口。启用邮件通知时，将运行配置 `business.env` 中的 `PUBLIC_BASE_URL` 设为收件人实际可访问的地址。

### 2A. 使用预构建应用镜像

先加载根目录的四服务编排，再叠加[镜像配置](deploy/compose/images.yml)。配置已指向 `ghcr.io/wangjinyangx/`。逐条执行，遇到错误先停止并检查原因。

```powershell
$imageCompose = @('-f', 'docker-compose.yml', '-f', 'deploy/compose/images.yml')
docker compose @imageCompose config --quiet
docker compose @imageCompose pull postgres backend agent frontend
docker compose @imageCompose up -d --no-build --wait postgres backend
docker compose @imageCompose --profile storage-setup run --rm --no-deps agent-storage-provision
docker compose @imageCompose up -d --no-build --wait
docker compose @imageCompose ps
```

四个 GHCR 核心镜像均不包含用户数据库、私有配置、真实上传或向量索引。首次必须显式执行一次存储初始化；原有部署需要完整旧数据迁移而不是这条全新安装路线。`--no-build` 防止启动时重新构建应用。固定版本和验证来源见[核对镜像与附件](docs/operations/container-distribution.md#核对镜像与附件)。

### 2B. 从源码构建

四个核心服务都应从干净源码构建。Agent 的 `backend/evals/results/` 是评测输出，不会进入当前镜像；评测程序和用例仍保留。普通构建不需要恢复旧评测文件。要单独核实历史验收，可在带 v0.3.3 历史的完整 Git 检出中运行 `python tools/verify_historical_build_inputs.py`。

```powershell
$env:BUILD_REVISION = (git rev-parse HEAD).Trim()
docker compose config --quiet
docker compose build postgres backend agent frontend
docker compose up -d --no-build --wait postgres backend
docker compose --profile storage-setup run --rm --no-deps agent-storage-provision
docker compose up -d --no-build --wait
docker compose ps
```

源码构建的镜像可能与发布镜像不同。旧版 v0.3.0 标签的源码 Compose 不会传入浏览器 Key，该问题从 v0.3.1 起修正。详见[构建依赖与历史输入](docs/operations/container-distribution.md#源码构建与历史输入)。

### 3. 访问

两条路线的 `up --wait` 都会按依赖等待 PostgreSQL 和 Java `backend` 先后就绪，再启动 Agent 和前端。Agent 会向 Java 核对数据集身份，同时核对独立数据库、运行角色、版本以及相应初始化或完整迁移凭据。未完成初始化或旧数据迁移时拒绝启动，不自动创建空索引。若遇到失败，先按[单机手册](docs/operations/single-host.md#常用操作与配置更新)检查服务状态和日志。

打开 [http://127.0.0.1:8380](http://127.0.0.1:8380)，注册自己的账号并登录；没有默认账号密码。Java 业务数据库由 Flyway 初始化；Agent 独立数据库仅由显式的一次性存储初始化或历史迁移流程建立。模板仅把前端端口绑定到本机，Java、Agent 和 PostgreSQL 不开放宿主端口。

### 4. 首次使用

1. 先试一个城市、一天的行程。填写日期、出行偏好和已知预约，点击 **开始规划我的旅行**，核对需求与供应商额度后选择 **确认并生成**。
2. 生成后检查时间轴和待核验项。离开页面后，可从 **我的行程 → 任务状态** 查看进度，已保存的结果在 **行程记录** 中。
3. 在行程记录里打开 **AI 问答与改排**，试试[只问攻略或调整某一天](#怎样让助手改行程)。查看候选方案并确认后，重新打开原行程核对变化。

`healthy` 只说明服务就绪，不代表供应商凭据或真实旅行事实已通过验证。四服务使用结束后保留数据并停止：

```powershell
# 预构建路线继续使用同一组 -f 参数
docker compose @imageCompose stop
# 源码路线使用 docker compose stop
```

不要用 `down -v` 处理配置或启动问题。数据位置、已有七服务的启动与升级、备份及回退边界见[单机运行手册](docs/operations/single-host.md)。

### 5. 常见问题

- **端口占用**。在根目录 `.env` 把 `APP_PORT` 改为未使用的端口，例如 `8381`，并用同一端口访问。并行运行多个安装目录时，每套还需要独立的 Compose 项目名和数据目录。
- **数据库构建下载失败**。源码 Docker 构建需要 Alpine 等正式软件源。看到 APK 索引 I/O 错误时，确认正常访问对应官方源后才重试。预构建路线不需要重新编译数据库镜像。
- **GHCR 镜像层拉取失败**。可从 Release 下载同版本应用镜像归档，校验 SHA-256 后导入。[归档导入步骤](docs/operations/container-distribution.md#从发布归档导入镜像)
- **模型报错或地图不可用**。生成任务依赖服务端模型和高德 MCP，可从任务详情查看失败原因。底图依赖单独的浏览器 JS Key，修改后按[单机手册](docs/operations/single-host.md#常用操作与配置更新)重建前端容器。地图不可用时仍可查看、编辑和导出行程。

## 验证、开发与运维

修改源码后，可按贡献指南启动独立的数据库和离线验证栈，检查创建、调整和刷新行程等流程。真实模型和高德联调需要单独配置。输入、事实或有效期变化后需要重新核验。

核对发布来源、配置摘要和附件校验值，请查看[同版本镜像清单与源码材料](docs/operations/container-distribution.md#核对镜像与附件)。

- [贡献与按改动选择测试](CONTRIBUTING.md) · [安全政策](SECURITY.md) · [安全复核规则](docs/operations/security-review-policy.md)
- [时间规划与恢复](docs/operations/final-planning.md) · [事实与费用工作台](docs/operations/trip-operations.md) · [高德 MCP](docs/operations/amap-mcp.md)
- [账号与邮件](docs/operations/email-accounts.md) · [运营及个人数据](docs/operations/public-operations.md) · [对象存储](docs/operations/object-storage.md)
- [公开部署模板](docs/operations/public-deployment.md) · [运行治理](docs/operations/optimization-governance.md) · [发布与历史验收索引](docs/evidence/README.md)

SMTP、S3、公网 TLS、异地恢复和完整七服务克隆恢复仍需在目标环境独立联调。

## 许可证

原创代码采用 [MIT License](LICENSE)，版权署名 `W205614`。运行截图中的地图、供应商照片、第三方运行时、补丁及依赖保留各自条款，见[第三方通知](THIRD_PARTY_NOTICES.md)和[镜像许可与源码说明](docs/operations/container-distribution.md#许可来源和替换)。镜像中的 `/licenses` 与 Release 对应源码包共同提供原始通知、许可及必要构建材料。
