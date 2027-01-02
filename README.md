# AI 旅行规划助手

给出日期、预算和必去景点，AI 帮你安排国内自由行。沿地图核对路线，临时想少走路时，可以只改一天，对照新旧行程再决定。

<picture>
  <source media="(max-width: 600px)" srcset="docs/screenshots/v0.4.1/shanghai-walk-mobile.png">
  <img alt="上海手工行程的高德步行路线，依次经过外滩源33、外滩观景大道和南京路步行街" src="docs/screenshots/v0.4.1/shanghai-walk-desktop.png">
</picture>

当前正式版本：以 [Latest](https://github.com/WangJinyangX/langchain-trip-planner/releases/latest) 为准。本页的交付目标是 [v0.5.0](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.5.0)，包括四个 Linux/amd64 核心镜像、对应源码和校验附件。v0.5.0 上线前请使用 [v0.4.2 的启动说明](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.2/README.md)。已有数据请看[升级与回退](docs/operations/container-distribution.md#v050-升级与回退)。[改排效果与真实调用记录](docs/evidence/planning-v0.5.0.md)列出了测试条件和已知限制。

[安装与启动](#选择启动方式) · [首次规划](#4-首次使用) · [系统架构](#架构与目录) · [真实调用与验收](docs/evidence/README.md) · [开发指南](CONTRIBUTING.md)

## 上海一日游 · 沿江走到南京路

**外滩源33 → 外滩观景大道 → 南京路步行街**　[桌面端行程](docs/screenshots/v0.4.1/shanghai-walk-desktop.png) · [手机端地图](docs/screenshots/v0.4.1/shanghai-walk-mobile.png)

在 v0.4.1 开发期间的隔离界面中手工选择三个地点，点击 **查看步行路线**。这是实际地图演示，不是最终镜像的模型规划结果。高德返回两段步行轨迹，共 1,937 米，预计 26 分钟。切换日期可查另一天，路线缺段时只显示景点位置。桌面图中 240 元是三处景点的门票预留，实际票价、预约和开放时间仍需确认。

想让 AI 排一天的行程，可以先看[杭州案例的景点卡片和时间轴](docs/evidence/README.md#杭州一日游运行实拍)。不能错过的地点请填入 **必去景点**。

## 北京一日游 · 从规划到改排

这次历史实拍来自[另一次隔离验收](docs/evidence/README.md#北京一日游与改排)，使用 v0.4.0 开发期间的候选代码和合成账号，不是最终 v0.4.1 镜像的重新测试。旅行者要求必去故宫、避开八达岭，得到计划后又问「调整第 1 天，少走路，保留故宫博物院」。

| 操作 | 再次打开原行程时看到的内容 |
| --- | --- |
| 生成待确认方案 | 第 1 版仍安排故宫和中国国家博物馆，可以放弃提案 |
| 确认改排 | 第 2 版上午去恭王府，下午去故宫，重复确认会被拒绝 |

![北京改排确认后重新打开的第 2 版时间轴](docs/screenshots/v0.4.0/beijing-timeline.png)

**问答与引用**　问「故宫博物院的地址在哪？」时，首次生成未通过原文校验，系统回退到资料摘录。再要求保留完整地址行，回答中的第 2 条引用可在高德资料里核对到「地址: 景山前街4号」。引用能帮助读者核对原文，资料的时效仍需自行确认。

### 如何判断方案是否可靠

北京两次结果均为 **部分条件待核实**。高德地点查询和公交查询取得了结果，但一次步行线路请求返回 HTTP 503，景区内步行量也缺少可靠数据，无法断言改排后走得更少。应用不代订、不付款。请核实餐饮、开放时间、票价和预约后再出发。

<details>
<summary>查看北京行程的待核实事项</summary>

![北京行程工作台中需要核对的营业时间和预约事项](docs/screenshots/v0.4.0/beijing-summary.png)

</details>

v0.4.1 的[历史验收](docs/evidence/README.md#v041-正式交付与运行验收)另外验证了餐饮候选与公开引用身份修正。保留可信营业窗可安排的不同餐厅候选不等于全部餐次必能排入路线；天气超出近期预报范围、营业时间及预约仍按实际信息明确待核。公开知识引用可核对已存索引标识与来源类别，不替代原文支持或时效核验。

### 怎样让助手改行程

如果早、午、晚餐有缺口，先看[未安排的餐次](docs/operations/final-planning.md#未安排的餐次)。有时保留早餐会挤掉午餐，或需要更长的接驳。结果页会列出当前快照下能排出的取舍和估算费用。可以从这里改排当天，先看新方案，再决定是否确认。

下图使用合成行程演示两步操作。先看保留早餐要付出的代价。这个例子会增加 30 分钟接驳，午餐无法保留，预算预留减少 40 元。

![早餐可行替代方案与午餐变化](docs/screenshots/v0.5.0/meal.png)

提交改排请求后，核对新版提案中的活动、费用和日期范围。原行程在确认前保持不变。若事实已过期，需要重新预览。 餐厅最晚入场限制用餐开始时刻，用餐仍须在营业、餐次和当天时间窗内结束。若末尾独立说“算了”或“取消”，本轮改排和待补充澄清会撤回，不影响已运行的任务。两张截图来自同一前端树的离线合成浏览器回归，不是实地可订性或本次正式镜像验收证明。

![待确认的单日改排提案、行程版本和允许修改的日期](docs/screenshots/v0.5.0/proposal.png)

- **调整路线**　规划时选择公共交通、自驾、步行或混合，可填写景点间步行上限。在结果页核对每一段的时间和距离。遇到路线缺失，先核对起终点，再调整当天安排。景区内部步行不计入上限。

- **自动识别**　多日行程里说“别太累，想吃火锅”，助手会先追问日期。回复“第二天”生成当日方案，回复“取消”结束追问。
- **只问攻略**　开启 RAG 后，例如“故宫博物院的地址在哪？”可查看资料摘录和引用，证据不足时会提示。提问不会修改行程。
- **指定改排**　选中日期，点击 **生成待确认方案**，再到 **查看全部任务** 对照原方案和新时间轴，确认后再分享。只读链接可以撤销，也可以导出 PNG、PDF 和离线 HTML。

[行程工作台](docs/operations/trip-operations.md) · [时间约束和改排权限](docs/operations/final-planning.md#输入方案与权限) · [更多界面与旧版验收](docs/evidence/README.md#杭州一日游运行实拍)

## 选择启动方式

以下命令在项目根目录使用 **PowerShell** 执行，面向**全新四服务安装**。已有七服务环境请查看[日常启动方式](docs/operations/single-host.md#现有七服务部署操作)和 [升级步骤](docs/operations/container-distribution.md#v050-升级与回退)。

选 **2A** 从 [GHCR](https://github.com/WangJinyangX?tab=packages&repo_name=langchain-trip-planner) 拉取四个核心镜像，或选 **2B** 从源码构建。下方命令适用于 v0.5.0 发布后的四镜像与源码。使用其他版本请按[对应版本](https://github.com/WangJinyangX/langchain-trip-planner/releases)的说明操作。另见[校验与离线导入](docs/operations/container-distribution.md)和[宿主开发](CONTRIBUTING.md)。

> **从旧版升级**　v0.4.2 用户按[v0.5.0 升级与回退](docs/operations/container-distribution.md#v050-升级与回退)切换。v0.4.1 和 v0.4.0 用户先核对[v0.4.2 升级步骤](docs/operations/container-distribution.md#v042-升级与回退)。以上版本均保留现有双库。从更早版本升级时请注意，v0.4.0 将 Agent 索引与计量账本迁入独立的 PostgreSQL 数据库。请先按[迁移手册](docs/operations/agent-postgresql-storage.md)验证备份、隔离恢复和原向量转换。保留旧版完整回退副本，已有数据集禁止执行首次初始化。

发布目标为 **Linux/amd64**。Windows 可使用 Docker Desktop 的 Linux 容器模式。两条 Docker 路线都需要 Docker Compose、Git、用于配置生成的 Python 3.11+ 与 pip；无需在宿主安装 JDK 或 Node。源码冷构建还会下载编译工具和依赖，时间及资源需求明显高于拉取应用镜像。

### 1. 获取发布源码并准备配置

预构建镜像和源码构建都使用以下发布标签。已有检出请先核对版本和本地修改。

```powershell
git clone --branch v0.5.0 https://github.com/WangJinyangX/langchain-trip-planner.git
cd langchain-trip-planner
Copy-Item backend/.env.example backend/.env
python -m pip install -c backend/requirements-lock.txt python-dotenv
```

完整 clone 保留维护工具需要的历史对象，不加 `--depth`。GitHub 自动源码 ZIP 可以阅读源码，但不代替完整安全复核环境。

要生成真实行程，请先在复制的[后端配置模板](backend/.env.example)中填写文本模型和高德 MCP 配置。高德 Web 服务 Key 在下一步生成配置后填写。请求会向供应商发送相关输入，可能产生费用。单机默认使用本地上传和普通注册，无需另配 S3、SMTP 或公网域名。

| 文件 / 变量 | 用途 |
| --- | --- |
| `backend/.env`：`LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL_ID` | 后端文本模型；模板默认 `https://api.openai.com/v1` 与 `gpt-6.1-sol`，须具备对应模型权限 |
| `deploy/runtime/business.env` 中的 `AMAP_REST_API_KEY`（生成后填写） | Java 使用的高德 Web 服务 Key |
| `backend/.env`：`AMAP_MCP_API_KEY` | Agent 使用的高德 MCP Key；生成器映射为 Agent 的 `AMAP_API_KEY` |
| 项目根 `.env` 的 `AMAP_WEB_JS_KEY` | 2A 发布镜像和 2B 当前源码均在前端容器启动时加载，浏览器可见。宿主 Vite 开发单独使用 `frontend/.env` 中的 `VITE_AMAP_WEB_JS_KEY` |

`LLM_BASE_URL` 填 API 根路径，不附加 `/chat/completions`。模型、Embedding、服务端高德密钥只能放后端；浏览器 Key 类型不同，不能混用。

首次只体验行程规划，可将 `RAG_ENABLED=false`。开启 RAG 时模板使用 `text-embedding-3-large`／3072 维，视觉默认 `gpt-6.1-sol`；各自密钥留空时按模板继承后端模型密钥。**更换供应商时**，请分别核对文本、视觉、嵌入三组服务地址和密钥。模板单独设置了 `VISION_BASE_URL` 和 `EMBEDDING_BASE_URL`，只修改 `LLM_BASE_URL` 不会同步这两个地址。已有向量数据切换模型、端点或维度前，先按[索引迁移手册](docs/operations/openai-migration.md)处理。

首次安装时，在项目根目录运行以下命令。已有部署请查阅[运行配置与生效方式](docs/operations/single-host.md#常用操作与配置更新)。

```powershell
python backend/scripts/prepare_java_deployment.py
$env:BUILD_REVISION = (git rev-parse HEAD).Trim()
```

**首次启动前**，打开 `deploy/runtime/business.env`，在已有的 `AMAP_REST_API_KEY` 单引号内填写高德 Web 服务 Key。保留自动生成的 `JWT_SECRET_KEY`。这两项只在该文件中维护。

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
TRIP_VERSION=v0.5.0
APP_PORT=8380
AMAP_WEB_JS_KEY=
```

`TRIP_VERSION` 仅用于 2A，须与发布标签一致。2B 可省略这一行。PowerShell 会话中的同名变量优先。浏览器 JS Key 可留空查看文本行程。需要地图时填写自己的 JS API Key。端口冲突时可改为 `APP_PORT=8381`，访问时也要使用新端口。启用邮件通知时，将运行配置 `business.env` 中的 `PUBLIC_BASE_URL` 设为收件人实际可访问的地址。

### 2A. 使用预构建应用镜像

先加载根目录的四服务编排，再叠加[镜像配置](deploy/compose/images.yml)。配置已指向 `ghcr.io/wangjinyangx/`。逐条执行，遇到错误先停止并检查原因。

```powershell
$imageCompose = @('-f', 'compose.yaml', '-f', 'deploy/compose/images.yml')
docker compose @imageCompose config --quiet
docker compose @imageCompose pull postgres backend agent frontend
docker compose @imageCompose up -d --no-build --wait postgres backend
docker compose @imageCompose --profile storage-setup run --rm --no-deps agent-storage-provision
docker compose @imageCompose up -d --no-build --wait
docker compose @imageCompose ps
```

四个 GHCR 核心镜像均不包含用户数据库、私有配置、真实上传或向量索引。首次安装须显式执行一次存储初始化。已有双库的部署请按[升级与回退](docs/operations/container-distribution.md#v050-升级与回退)切换，跳过初始化。v0.4.0 以前的部署须先按[迁移手册](docs/operations/agent-postgresql-storage.md)核对数据。`--no-build` 防止启动时重新构建应用。固定版本和验证来源见[核对镜像与附件](docs/operations/container-distribution.md#核对镜像与附件)。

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

本地构建与发布镜像的摘要可能不同。详见[构建依赖与历史输入](docs/operations/container-distribution.md#源码构建与历史输入)。

### 3. 访问

两条路线的 `up --wait` 都会按依赖等待 PostgreSQL 和 Java `backend` 先后就绪，再启动 Agent 和前端。Agent 会向 Java 核对数据集身份，同时核对独立数据库、运行角色、版本以及相应初始化或完整迁移凭据。未完成初始化或旧数据迁移时拒绝启动，不自动创建空索引。若遇到失败，先按[单机手册](docs/operations/single-host.md#常用操作与配置更新)检查服务状态和日志。

打开 [http://127.0.0.1:8380](http://127.0.0.1:8380)，注册自己的账号并登录；没有默认账号密码。Java 业务数据库由 Flyway 初始化；Agent 独立数据库仅由显式的一次性存储初始化或历史迁移流程建立。模板仅把前端端口绑定到本机，Java、Agent 和 PostgreSQL 不开放宿主端口。

### 4. 首次使用

1. 先试一个城市、一天的行程。填写日期、出行偏好和已知预约，点击 **开始规划我的旅行**，核对需求与供应商额度后选择 **确认并生成**。
2. 生成后检查时间轴和待核验项。离开页面后，可从 **我的行程 → 任务状态** 查看进度，已保存的结果在 **行程记录** 中。
3. 在行程记录里打开 **AI 问答与改排**，选择[指定改排](#怎样让助手改行程)调整某一天。启用 RAG 后也可以只问攻略。查看候选方案并确认后，重新打开原行程核对变化。

`healthy` 只说明服务就绪，不代表供应商凭据或真实旅行事实已通过验证。四服务使用结束后保留数据并停止：

```powershell
# 预构建路线继续使用同一组 -f 参数
docker compose @imageCompose stop
# 源码路线使用 docker compose stop
```

不要用 `down -v` 处理配置或启动问题。数据位置、已有七服务的启动与升级、备份及回退边界见[单机运行手册](docs/operations/single-host.md)。

### 5. 常见问题

<details>
<summary>端口、构建、下载和供应商排查</summary>

- **端口占用**。在根目录 `.env` 把 `APP_PORT` 改为未使用的端口，例如 `8381`，并用同一端口访问。并行运行多个安装目录时，每套还需要独立的 Compose 项目名和数据目录。
- **数据库构建下载失败**。源码 Docker 构建需要 Alpine 等正式软件源。看到 APK 索引 I/O 错误时，确认正常访问对应官方源后才重试。预构建路线不需要重新编译数据库镜像。
- **GHCR 镜像层拉取失败**。可从 Release 下载同版本应用镜像归档，校验 SHA-256 后导入。[归档导入步骤](docs/operations/container-distribution.md#从发布归档导入镜像)
- **模型报错或地图不可用**。生成任务依赖服务端模型和高德 MCP，可从任务详情查看失败原因。底图依赖单独的浏览器 JS Key，修改后按[单机手册](docs/operations/single-host.md#常用操作与配置更新)重建前端容器。地图不可用时仍可查看、编辑和导出行程。

</details>

## 架构与目录

```mermaid
flowchart LR
    U[浏览器] --> F[Vue 前端 / Nginx]
    F --> J[Java 业务 API]
    J --> P[(Java 业务库)]
    J --> A[Python / LangGraph Agent]
    J --> R[高德 Web 服务]
    A --> M[文本 / 视觉 / Embedding 模型]
    A --> T[高德 MCP]
    A --> C[(trip_agent / pgvector)]
    subgraph DB[同一 PostgreSQL 17.12 服务]
        P
        C
    end
    U -. 可选 JS Key .-> S[高德浏览器 SDK]
```

Java 负责账号、行程版本、任务调度与权限判定。LangGraph 并行查询候选和天气，模型编排每日草案，本地求解器核对时间窗和路线。开启 RAG 后，Agent 结合关键词和 3072 维向量检索，依据 Java 的可见性判断筛选结果。

同一数据库服务内，Java 业务库和 Agent 库各自保存数据。后者保留索引代次、删除水位和显式启用的评测账本。日常 Agent 仅使用运行角色。升级时要暂停两侧写入，在同一静止点备份并核对恢复结果。[数据边界与回退](docs/operations/agent-postgresql-storage.md)

| Compose 服务 | 目录 | 源码构建 | 职责 |
| --- | --- | --- | --- |
| `frontend` | [frontend/](frontend/) | [Dockerfile](frontend/Dockerfile) | 页面、行程工作台、导出与浏览器地图 |
| `backend` | [business-backend/](business-backend/) | [Dockerfile](business-backend/Dockerfile) | Java 业务服务、Flyway 迁移与任务调度 |
| `agent` | [backend/](backend/) | [Dockerfile](backend/Dockerfile) | Python Agent、LangGraph、高德工具和 RAG |
| `postgres` | [deploy/docker/](deploy/docker/) | [postgres.Dockerfile](deploy/docker/postgres.Dockerfile) | 固定 PostgreSQL 17.12 + pgvector 1.0.0 镜像与独立业务、Agent 数据库 |

[接口契约](contracts/README.md)区分公开运营 API 与 Java 调用 Agent 的内部协议。[开发指南](AGENTS.md)介绍各模块的调用关系和测试入口。[脚本索引](docs/operations/scripts.md)列出服务脚本和仓库维护工具。

### 构建与编排索引

<details>
<summary>开发、生产与隔离测试的 Compose 文件及加载顺序</summary>

从仓库根目录运行 Compose。下表中每个文件对应一个 `-f` 参数，按从左到右的顺序传入。验证配置已在文件内引用所需的基础服务，单独传入即可。

| 用途 | 配置及顺序 |
| --- | --- |
| 本地四服务 | [compose.yaml](compose.yaml) 从源码构建。使用已发布应用时再叠加 [images.yml](deploy/compose/images.yml) |
| 新建单机环境 | [production.yml](deploy/compose/production.yml) 独立使用，可选 `--profile monitoring`。已有部署保留原编排和挂载 |
| 公开入口与外部数据库 | 在 production.yml 后追加 [public.yml](deploy/compose/public.yml)。[cloud-db.yml](deploy/compose/cloud-db.yml) 只覆盖原 Java 外部数据库配置。使用外部数据库前请查阅[双库部署限制](docs/operations/public-deployment.md) |
| 离线迁移与整栈回归 | [migration.yml](deploy/compose/validation/migration.yml) 验证迁移，[validation.yml](deploy/compose/validation/validation.yml) 包含监控与通知验证 |
| 开发和公开功能测试 | [public-validation.yml](deploy/compose/validation/public-validation.yml) 提供测试依赖，[public-e2e.yml](deploy/compose/validation/public-e2e.yml) 用于浏览器回归，[public-edge-validation.yml](deploy/compose/validation/public-edge-validation.yml) 用于代理和通知验证，其[专用配置](deploy/edge/validation/)与生产边缘入口放在一起 |

前端和 Java 共用同一套 Alpine 构建材料。Compose 自动传入共享上下文，使用 Docker CLI 时请按[单独构建说明](docs/operations/container-distribution.md#单独构建前端和-java-服务)指定 trip-alpine。

[配套镜像目录](deploy/docker/)还提供 [Caddy](deploy/docker/caddy.Dockerfile)、[Prometheus](deploy/docker/prometheus.Dockerfile) 和 [Alertmanager](deploy/docker/alertmanager.Dockerfile) 的构建文件。生产模板的告警接收器复用 Agent 构建上下文并指定[接收脚本](backend/scripts/operational_alert_receiver.py)。[独立接收器镜像](deploy/docker/alert-receiver.Dockerfile)以仓库根目录为构建上下文，使用[专属排除规则](deploy/docker/alert-receiver.Dockerfile.dockerignore)。

</details>

[开发与浏览器回归](CONTRIBUTING.md) · [Agent 评测](docs/operations/agent-evaluation.md) · [性能与可靠性](docs/operations/performance-reliability.md)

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
