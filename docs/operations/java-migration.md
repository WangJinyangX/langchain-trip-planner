# Java 业务服务迁移与升级

从 v0.3.0 更新到 v0.3.1 请先看[应用升级步骤](container-distribution.md#v031-升级)。两版数据库均为 Flyway V23，已登记的部署无需重复登记数据集。

## 配置与数据

见[单机运行手册 · 配置与数据](single-host.md#配置与数据)。

## 现有七服务部署操作

见[单机运行手册 · 现有七服务部署操作](single-host.md#现有七服务部署操作)。

## 健康与故障检查

见[单机运行手册 · 健康与故障检查](single-host.md#健康与故障检查)。

<a id="备份和恢复当前停用"></a>

## 备份和恢复

升级前准备业务数据库、原件、索引、账本和配置备份，并在隔离环境验证。七服务另存监控配置及对应数据卷。

历史 Java/Flyway-v2 备份覆盖原业务库、上传、Chroma、账本、有效私有配置及镜像标识；新 Java/Flyway-AgentPG-v3 需要同停写窗两个实际数据库、Agent 13表与原序列/角色/原迁入凭据的完整独立恢复证据，从实际容器读取持久挂载和 Compose 文件；恢复时校验哈希并使用独立网络、数据库和目录中的禁用 workers 克隆。操作命令见[备份与恢复流程](final-planning.md#备份迁移与回退)，云库另见[外部 PostgreSQL 备份](cloud-postgresql-backup.md)。

本机 Windows 任务 `TripPlanner-AutomatedBackup` 保持停用。以下命令只核查任务状态。

```powershell
Get-ScheduledTask -TaskName TripPlanner-AutomatedBackup | Select-Object TaskName,State
```

今后生成的手工恢复点应保存在私有目录。异机副本和定时调度须先选定目标。私有配置、管理员凭据及业务数据不提交 GitHub。

## 升级与全新部署

仓库默认 `docker-compose.yml` 提供四核心服务模板；既有部署升级必须继续使用原 Compose 文件、项目名、私有配置与挂载。已有七服务请沿用原私有编排，参见[单机升级说明](single-host.md#现有七服务部署操作)。`deploy/compose/production.yml` 是独立的新环境，默认项目名为 `trip-production`，读取 `deploy/runtime-production/*.env`，不能通过换 Compose 文件来迁移已有资料。

下列命令只适用于空数据集和模板内置的 PostgreSQL。按顺序分步执行，任一步失败都应停止。原生 Linux 用户生成配置后，若宿主 UID 与 Agent 不同，请按[文件 ACL 说明](../../README.md#选择启动方式)只对 `deploy/runtime-production` 下的 `postgres.env`、两个 DSN 文件和 `agent-db-embedding.json` 授予 UID 1000 读取权限。

```powershell
python backend/scripts/prepare_java_deployment.py --output deploy/runtime-production
# 首次启动前，在 deploy/runtime-production/business.env 填写 AMAP_REST_API_KEY，保留自动生成的 JWT。
$stack = @('-f', 'deploy/compose/production.yml', '--profile', 'monitoring')
docker compose @stack config --quiet
docker compose @stack build
docker compose @stack up -d --no-build --wait postgres backend
docker compose @stack --profile storage-setup run --rm --no-deps -T agent-storage-provision
docker compose @stack up -d --no-build --wait
```

新配置会分配 `DATASET_ID`。业务数据库、上传与 Agent 持久目录的标记不匹配会拒绝启动。该标记识别环境身份，恢复和升级另须核对成套备份的时点及内容。

既有数据首次启用登记时，应在维护窗口停止写入，保留 PostgreSQL 可读，先成套备份，再执行检查。以下仅适用于尚未登记的数据集，示例路径必须替换为实际备份；本机七服务已完成登记，直接使用现有配置：

```powershell
python backend/scripts/backup_java_deployment.py --output backups/pre-optimization-YYYYMMDD-HHMM --archive-images
python backend/scripts/enroll_dataset.py --backup backups/pre-optimization-YYYYMMDD-HHMM --runtime deploy/runtime
# 上一步校验原表原列与三套持久文件后，显式登记同一数据集：
python backend/scripts/enroll_dataset.py --backup backups/pre-optimization-YYYYMMDD-HHMM --runtime deploy/runtime --execute
```

登记后准备私有运行配置与已验证镜像，再使用原 Compose 文件启动。升级前备份配置，按[模型配置更新](openai-migration.md#已有环境更新配置)核对实际目录、空值和 Key。升级工具会重写 `business.env` 和 `agent.env`，并把 Agent 的地图通道设为 MCP。

登记失败时先核对数据归属，保留原卷及标记。需要回退数据时，从已验证备份恢复到新的隔离数据库和文件目录。

## 临时验证环境

`deploy/compose/validation/validation.yml` / `deploy/compose/validation/migration.yml` 仅用于离线夹具验证；`trip-validation` 不作为第二套日常服务常驻。CI 创建后销毁；本地验证后按项目名 `down`，不执行全局 Docker prune。

清理验证资源时保留现有持久卷、宿主业务数据目录和私有配置；旧 Python 回滚镜像已另经用户确认删除。清理恢复克隆时只删除明确核对的克隆容器，不能按宽泛前缀误删日常七服务，更不能操作其他项目。

## 能力与测试归属

| 能力 | 当前实现 | 验证入口 |
|---|---|---|
| 登录、注销、偏好、账号隔离 | Java UsersController / Security | Java 测试、`java_api_contract_smoke.py` |
| 幂等、额度、任务、取消、超时 | Java TaskService + Agent 执行协议 | Java PostgreSQL 测试、HTTP 场景、重启／断流脚本 |
| 生成约束、预算、路线降级与质量分类 | Python Agent / `finalize_plan`；Java 仅做 `TrustedCandidates` 与协议校验 | pytest、共享协议、HTTP 业务场景 |
| 历史、编辑、改排、草稿应用 | Java HistoryController | 版本／所有者测试、Playwright |
| 原文件、审核、发布 | Java KnowledgeService + Agent extraction | `java_knowledge_smoke.py`、Agent 解析故障测试 |
| 向量同步与重建 | Java outbox + Agent indexing/rebuild | 稳定 ID、版本、墓碑、Java 快照冲突、检索回查 |
| 公开天气／路线、手工组装与主动复核 | Java 高德 REST | Java 网关测试、缓存／错误映射、Agent 停机演练 |
| 公开 POI 与图片 | Java 入口 → Agent MCP 查询，Java 同源图片代理 | MCP 协议、入口鉴权、图片来源与占位测试 |
| 旅游生成、路线、约束、模型、检索与解析 | Python Agent + 高德 MCP | pytest、MCP 协议、RAG／视觉故障用例 |
| 数据恢复与通知 | 当前 Java 运维脚本 | `java_recovery_drill.py`、`notification_smoke.py` |

清理前的 255 项 Python 测试包含已退役业务代码测试。当前业务接口由 Java 和 HTTP 测试覆盖，Python 测试覆盖 Agent；各自结果按对应版本记录。

## 付费能力与单机边界

资料解析、索引重建和真实生成可能计费，执行前需另行确认预算。取消、超时或断流前已发出的请求仍可能计费。

本机日常七服务已包含 Prometheus、Alertmanager 与本地持久收件箱；外部邮件／Webhook 接收端配置见[公开部署手册](public-deployment.md#外部告警)。公开入口不暴露指标和内部服务。定时备份保持停用，手工恢复点按[备份和恢复](#备份和恢复)维护；实际接收人送达和长期容量待目标环境验证，多机高可用尚未实现。

## 历史验收与迁移记录

以下版本、路径和统计仅记录当时的操作。恢复前以当前持有的备份载荷、校验清单和隔离演练为准。

2026-11-07 本机已完成官方 OpenAI 配置切换、全量索引迁移及三应用更新，保留原挂载和持久预算。当时结果见[2026-11-07 收尾记录](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/personal-closure-20261107/report.md)，2026-10 的部署信息保留在[历史记录](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/optimization-20261026/daily-effective-deployment-public.json)。

v0.2.3 升级前的私有恢复点已校验 12 个载荷，并在隔离环境核对 47 张表和 1,504 行。

已退役的 v0.1.11 恢复点曾在隔离环境核对 47 张表、1,133 行和 13 个备份载荷。候选后端沿用 21 条 Flyway 记录，当时的回退使用 v0.1.10 的三个应用摘要及与该版本兼容的数据和配置。[v0.1.10 恢复记录](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/operations/container-distribution.md#v0110-的不可变身份)

## V4 数据完整性升级

`V4__business_integrity_versions_audit.sql` 会增加业务外键、状态约束、行程版本和审计事件。它在修改结构前先检查孤儿用户／资料关系与非法状态；命中时 Flyway 会明确失败，不删除、不改绑任何历史数据。正式升级前必须在恢复克隆中运行，并逐项确认以下查询结果：

```sql
SELECT r.id,r.user_id FROM trip_records r LEFT JOIN users u ON u.id=r.user_id WHERE u.id IS NULL;
SELECT t.id,t.user_id,t.record_id FROM trip_tasks t LEFT JOIN users u ON u.id=t.user_id WHERE u.id IS NULL;
SELECT c.id,c.user_id,c.active_trip_id FROM assistant_conversations c LEFT JOIN users u ON u.id=c.user_id WHERE u.id IS NULL;
SELECT d.id,d.submitted_by,d.reviewed_by FROM knowledge_documents d
  LEFT JOIN users submitter ON submitter.id=d.submitted_by
  LEFT JOIN users reviewer ON reviewer.id=d.reviewed_by
  WHERE submitter.id IS NULL OR (d.reviewed_by IS NOT NULL AND reviewer.id IS NULL);
```

本项目历史记录中曾保留“原用户已不存在”的迁移数据，因此不能把 V4 失败误判为程序故障，也不能临时关闭外键。应由数据所有者在备份后明确选择恢复原账号主体、导出并归档这些记录，或依法删除；完成后再重跑迁移。升级成功后，删除行程会事务性撤销分享、解绑会话、写 RAG 删除墓碑并删除含完整计划的版本快照，脱敏审计事件继续保留。

2026-09-17 的 V3→V4 迁移曾为缺失的账号建立不可登录的归档主体。该处置只适用于当时的数据。其他环境需要先确认记录归属，再决定如何处理。详见[当时的修复和校验记录](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.3.1/docs/operations/java-migration.md#v4-数据完整性升级)。

## 迁移历史与旧版本回滚

旧 Python 架构的回滚镜像已经移除，原备份目录和历史归档也已退役。[迁移时的数据统计、归档路径及原始提交](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.3.1/docs/operations/java-migration.md#迁移历史与旧版本回滚)仅供追溯。查阅旧工具请使用独立目录，禁止将旧代码连接到当前业务库。恢复现有部署须使用与 Java 和 Agent 版本匹配的成套数据及配置。
