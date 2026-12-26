# 单机运行手册

首次安装使用 [README 四服务流程](../../README.md#选择启动方式)，安装后见[四服务维护](#首次安装后的四服务维护)。以下七服务示例只适用于已持有私有编排的维护者。

以下示例使用 Compose 项目名 `langchain-trip-planner`。执行前请替换为现有项目名，核实下列端口和卷名。

| 服务 | 用途 |
|---|---|
| `frontend` | Nginx 与 Vue 页面，本机入口 `127.0.0.1:8380` |
| `backend` | Java 业务服务、任务调度与业务数据库访问 |
| `agent` | Python / LangGraph 规划、检索与解析 |
| `postgres` | PostgreSQL 17.12 / pgvector 1.0.0，独立业务与 Agent 数据库 |
| `prometheus` | 指标与告警规则，本机入口 `127.0.0.1:19390` |
| `alertmanager` | 告警分组、去重与恢复通知 |
| `alert-receiver` | 本地持久告警收件箱 |

七服务使用已有的私有编排和环境文件。仓库根目录的四服务模板仅供首次安装，不能用于替换已有部署。

更新到新 PostgreSQL/pgvector 架构前查阅 [Agent 数据完整迁移](agent-postgresql-storage.md)；旧版本仍使用对应标签的运行说明。实际镜像引用见私有 Compose 的 `services.*.image`，实时状态以 `ps -a` 为准。

按原有策略保留备份设置，升级后核对计划任务和最近一次成功记录。Prometheus 根据数据库中的备份成功心跳判断新鲜度。本机心跳超过 24 小时、异机心跳缺失或超过 48 小时，各持续 5 分钟后触发相应告警。手工恢复点是否仍可用需核对实际载荷与校验清单。[备份与恢复](java-migration.md#备份和恢复)

管理页面 `/admin/operations`、`/knowledge/admin` 需要管理员身份和 MFA。维护者应在私有目录保存自己的凭据。

## 配置与数据

下列文件以私有编排的 `env_file` 为准。根目录四服务模板首次生成的对应文件位于 `deploy/runtime/`，两套路径不能混用。

- Java 配置：`business.env`；仅它持有运行时业务数据库和用户 JWT 配置。
- Java 地图配置：`business.env` 中的 `AMAP_REST_API_KEY` 与有界缓存 TTL；公开天气／路线、手工组装及用户主动复核使用此通道。公开 POI 搜索／详情经 Java 转发到 Agent MCP，图片由 Java 同源代理读取 Agent 返回的可信地址。
- Agent 配置：`agent.env`；模型、`AMAP_API_KEY`、embedding、视觉、内部密钥与固定 Java 地址；新版本另以只读文件注入独立 Agent 运行 DSN，不共享 Java 业务库，也不注入数据库管理或迁移 DSN。首次配置脚本将源文件中的 `AMAP_MCP_API_KEY` 转入运行配置的 `AMAP_API_KEY`。
- 模型和向量维度以现有配置为准，核对[模型与索引迁移记录](openai-migration.md#本机全量迁移结果2026-11-07)。

- PostgreSQL 配置：`postgres.env`；继续使用原数据库凭据。
- PostgreSQL：`langchain-trip-planner_java_business_data` 数据卷。
- 原文件：`backend/data/knowledge_uploads`，Java 管理。
- 向量：新版本由独立 Agent PostgreSQL/pgvector 数据库保存原向量与代次；旧 `backend/data/chroma` 及原数据集身份标识用于历史迁移/回退保护，正式验收之前不能删除。模型／维度变更须受控重建，不能以重建冒充原数据迁移。
- 非数据库运行文件与旧操作账本：`backend/data/agent-runtime`；新显式计量账本在独立 Agent PostgreSQL/pgvector 数据库中，保原未知状态、历史金额及调用预算。旧文件只能在完整迁入与回退验证后清退，不能通过删除任何账本重置预算或重放旧执行。
- 监控配置：`deploy/monitoring/prometheus.yml`、`deploy/monitoring/alerts.yml`、`deploy/monitoring/alertmanager.yml`；沿用既有只读挂载。
- 监控数据卷：`langchain-trip-planner_daily_prometheus`、`langchain-trip-planner_daily_alerts`、`langchain-trip-planner_daily_alert_inbox`；指标、告警状态与收件箱独立持久化。

首次安装时，`prepare_java_deployment.py` 只创建新目录，默认开启 workers、关闭验收预算模式。生成配置后、首次启动前，在私有 `business.env` 中填写 `AMAP_REST_API_KEY`。生成脚本只从 `backend/.env` 获取高德 MCP 密钥 `AMAP_MCP_API_KEY`。已有环境沿用私有配置，勿随意更换 JWT Key。确需批量同步时，先核对[升级脚本的覆盖范围](openai-migration.md#已有环境更新配置)。`--upgrade-existing` 只能按当前 [Agent 存储升级手册](agent-postgresql-storage.md)在已验证的隔离副本上使用，不能替代实际存储迁移、角色和回退验收。原配置不得覆盖或重生成。

## 现有七服务部署操作

升级前先停写、备份并验证恢复。若私有编排仍绑定旧版仓库 `deploy/` 下的三个监控文件，将宿主源路径改到 `deploy/monitoring/`，保留容器内目标、只读属性、项目名和数据卷。自定义配置继续使用原文件。检查编排后重建受影响的监控容器，单独启动旧容器不会更新挂载。

以下命令在项目根目录执行，显式选择现有七服务配置。查看状态和日志不会启动容器：

```powershell
$dailyCompose = (Resolve-Path -LiteralPath (Read-Host '现有七服务 Compose 文件路径') -ErrorAction Stop).Path
docker compose -p langchain-trip-planner -f $dailyCompose config --quiet
if ($LASTEXITCODE) { throw '请核对原项目和编排文件' }
docker compose -p langchain-trip-planner -f $dailyCompose ps -a
docker compose -p langchain-trip-planner -f $dailyCompose logs --tail 100 backend agent frontend prometheus alertmanager alert-receiver
```

需要日常使用时，以下命令启动已有七个容器；暂停时停止全部七服务，保留配置、镜像、数据卷与绑定目录。仅在需要运行服务时执行 `start`：

```powershell
docker compose -p langchain-trip-planner -f $dailyCompose start --wait postgres backend
if ($LASTEXITCODE) { throw '请检查 PostgreSQL 和 Java 的就绪状态' }
docker compose -p langchain-trip-planner -f $dailyCompose start --wait agent frontend prometheus alertmanager alert-receiver
```

暂停时执行以下命令，保留数据和已有容器。

```powershell
docker compose -p langchain-trip-planner -f $dailyCompose stop
```

修改运行环境文件后，需要重建容器才能载入新配置。以 Agent 为例，先按上方命令启动并等候 PostgreSQL 和 Java 就绪，再执行 `docker compose -p langchain-trip-planner -f $dailyCompose up -d --no-deps --no-build --pull never --force-recreate --wait agent`。应用升级先准备并验证新镜像，再更新原配置中的镜像引用，保留现有环境文件、挂载、端口与运行限制。

Agent 启动时向 Java 核对 `DATASET_ID`，同时验证独立数据库与运行角色、实际 schema/版本及新建或旧迁移状态；Java 启动短暂连接失败可有限重试，身份不符立即停止。已有部署须通过完整正式整体启动验收；下面的分阶段启动仅为明确排查与旧版兼容方式，不代表已完成整体启动测试。首次安装与公开部署的 Compose 已声明 `agent → backend(service_healthy)`；维护既有停止的容器时仍按上面的两阶段命令启动，避免在 Java 尚未就绪时触发 Agent 的连接失败退出。

## 健康与故障检查

Java 存活检查不调用模型，就绪检查验证数据库、迁移和本地必要配置；前端依赖 Java 健康。Agent 就绪检查验证 AI 服务本身。停止 Agent 的演练中，检查登录、收藏、手工行程、Java 路线、历史、分享和导出继续服务；经 Agent 的 POI 查询与智能规划返回 `AGENT_UNAVAILABLE`。启动后检查 readiness，再执行对应业务流程。

Java 重启中的运行任务标为 `PROCESS_INTERRUPTED`，用户显式重试，不自动重新计费生成。当前采用单实例 PostgreSQL advisory lock；数据库异常后应检查并重启唯一 Java 实例，不另起第二套 workers。

内部 Prometheus 从 Java 的 `/actuator/prometheus` 抓取 Actuator/Micrometer 指标；Nginx 对公网入口显式拒绝 `/actuator/*`、`/metrics` 和 `/internal/*`。`X-Request-ID` 会进入 Java MDC、任务记录、审计事件和 Java→Agent 请求头，排障时应以该字段关联日志，不把用户 ID、任务 ID或提示词作为指标标签。

## 日常备份与安全维护

长期保存预约、实付或原始资料时，按能接受的数据丢失窗口做手工备份。升级前、录入难以重建的数据后优先备份。暂停业务后端和 Agent，通过适用版本的备份工具保存 Java 与 Agent 两个数据库、上传、非数据库运行文件和私有配置，新架构完整备份使用 Java/Flyway-AgentPG-v3，并在隔离环境验证可以登录并打开原行程、核对预约与实付和读取对应资料。恢复点、镜像身份及本机启停方式见[备份和恢复](java-migration.md#备份和恢复)。

单机维护者负责跟进使用中的运行时和依赖安全通告。有适用于当前部署的通告或更新镜像时，按实际运行镜像的摘要复核并运行适用安全门禁。以扫描时的数据库与复核记录为准。历史发布的通过结果见[安全复核规则](security-review-policy.md)。

## 首次安装后的四服务维护

### 常用操作与配置更新

以下命令用于根目录 `docker-compose.yml` 的四核心服务环境。用预构建镜像安装的读者继续为每条 Compose 命令传入 `-f docker-compose.yml -f deploy/compose/images.yml`，执行 `up` 时加上 `--no-build`。本机现有七服务环境使用[私有 Compose 文件](#现有七服务部署操作)及对应 `runtime/` 目录。

```powershell
# 查看启动问题与最近日志
docker compose logs --tail 100 backend agent frontend
```

暂停服务并保留数据。

```powershell
docker compose stop
```

重新启动原容器。

```powershell
docker compose start --wait postgres backend
if ($LASTEXITCODE) { throw '请检查 PostgreSQL 和 Java 的就绪状态' }
docker compose start --wait agent frontend
```

上文首次生成配置后，根目录 Compose 实际读取的是 `deploy/runtime/*.env`；七服务仍读取私有编排指定的环境文件。后续修改 `backend/.env` 不会自动同步到运行配置，下表路径仅对应根目录四服务模板：

| 修改内容 | 修改位置 | 生效命令 |
|---|---|---|
| 文本模型、RAG、视觉配置 | `deploy/runtime/agent.env` | `docker compose up -d --force-recreate agent` |
| Java 服务端高德 Key | `deploy/runtime/business.env` 的 `AMAP_REST_API_KEY` | `docker compose up -d --force-recreate backend` |
| Agent 高德 Key | `deploy/runtime/agent.env` 的 `AMAP_API_KEY`（脚本从 `AMAP_MCP_API_KEY` 转入） | `docker compose up -d --force-recreate agent` |
| 前端地图 Key（源码构建） | 项目根 `.env` 的 `AMAP_WEB_JS_KEY` | `docker compose up -d --no-deps --no-build --force-recreate frontend`，完成后刷新浏览器 |
| 前端地图 Key（预构建镜像） | 项目根 `.env` 的 `AMAP_WEB_JS_KEY` | `docker compose -f docker-compose.yml -f deploy/compose/images.yml up -d --no-deps --no-build --force-recreate frontend`，完成后刷新浏览器 |

浏览器 Key 在容器启动时写入 `runtime-config.js`。仅宿主 Vite 开发读取 `frontend/.env` 的 `VITE_AMAP_WEB_JS_KEY`。v0.3.0 标签的源码构建不传入该 Key，使用该旧标签时请选择预构建路线。

`docker compose restart` 不会重新载入修改后的环境文件，应使用表中的重建容器命令。不要使用 `down -v` 或删除 `backend/data` 来排查问题；数据库卷、上传文件、索引及私有配置需要成套备份，详见[备份与恢复前提](java-migration.md#备份和恢复)。

### 常见问题

- **页面打不开或启动失败？** 先确认 Docker Desktop、所选部署的私有配置和容器状态；七服务环境按[运行手册](single-host.md#现有七服务部署操作)启动已有容器。根目录首次部署使用 `deploy/runtime`，查看 `docker compose ps` 和日志；端口冲突可修改 `APP_PORT`，首次构建失败时检查镜像和依赖下载网络。
- **能登录，但无法生成行程？** 检查 Agent 的运行配置中模型名称、API 地址、Key 是否匹配，以及高德 MCP 是否可访问。`AGENT_UNAVAILABLE` 表示 Agent 不可用；登录和历史查看仍可使用。
- **地图不显示或景点没图片？** 核对前端 JS API Key 的类型与高德控制台的安全配置、域名限制，再按上表让变更生效。某些景点没有可信图片时会显示占位提示。
- **为什么有资料缺口或降级结果？** 可能是路线、餐饮、天气或知识资料不足；未启用 RAG 时也可能缺少攻略上下文。请查看具体提示，调整或补充核验，不要把草稿当作完整方案。
- **中断后恢复是否重新扣费？** 兼容且未过期的阶段可以复用；已发送但尚未持久化响应的调用按不确定处理。新调用仍先预留预算，失败不退计数，实际费用以供应商账单为准。重复点击恢复使用同一幂等键不会创建多份执行。
- **30 天是否都能算出最优结果？** 输入仍支持 1–30 日，但求解器有候选、路线查询及总时间上限。达到上限会保留有效阶段并说明原因；返回的是有界搜索结果，长行程性能需按实际输入检查。
- **需要资料审核管理员？** 先注册账号，再在所选部署的 `business.env` 添加 `BOOTSTRAP_ADMIN_USERNAME=已注册的用户名`，使用同一 Compose 文件重建 `backend`。根目录四服务环境使用 `deploy/runtime/business.env`；本机七服务路径与命令见[运行手册](single-host.md#现有七服务部署操作)。
- **可以直接部署到公网吗？** 本指南面向本机单实例使用；公网部署还需配置 HTTPS、访问入口和备份策略。当前不提供多实例高可用部署。

迁移及恢复前提见[迁移与升级手册](java-migration.md)。

## 宿主容量检查

宿主容量可单独只读检查，无需启动日常服务：

```powershell
python tools/operations/single_host_inspection.py --path . --path (Read-Host "Docker 数据路径") --project langchain-trip-planner --output .codex-optimization/host-inspection.json
```

路径须替换为本机实际项目／Docker数据位置；可重复传入 `--path`，也可指定现有VHDX文件以同时记录文件大小。默认剩余空间低于10%返回非零，路径不存在或Docker读取失败也明确失败。该检查观测宿主文件系统；Linux卷空间、数据库WAL、应用健康和外部通知分别通过对应监控检查。命令只读，不安装任务、启动服务或启用备份。
