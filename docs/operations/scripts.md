# 服务端脚本索引

路径相对于仓库根目录。进程内评测见 [app/evals](../../backend/app/evals/)，隔离环境的替身服务集中在 [scripts/fixtures](../../backend/scripts/fixtures/)。首次安装只需配置生成脚本；日常七服务操作见[单机运行手册](single-host.md)。本机定时备份任务保持停用，手工备份与恢复按[维护流程](java-migration.md#备份和恢复)执行。

## 仓库级维护工具

| 入口 | 使用范围 |
|---|---|
| [tools/release/](../../tools/release/) | 按[镜像分发手册](container-distribution.md#维护发布)收集对应源码、补齐许可、封装候选和匿名验收 |
| [single_host_inspection.py](../../tools/operations/single_host_inspection.py) | 只读检查主机容量，可指定 Compose 项目查看容器清单 |
| [monitoring_image_smoke.py](../../tools/operations/monitoring_image_smoke.py) | 隔离验证告警镜像与接收端。默认接收端使用 Agent 的固定 Python 基础镜像，运行前需拉取该镜像，或用 `--receiver-image` 指定本地镜像。结果记录实际镜像 ID，安全工作流仅清理本次创建的对象。 |
| [nginx_dns_smoke.py](../../tools/operations/nginx_dns_smoke.py) | 在隔离网络更换后端地址，检查前端代理和流式响应，结束后保留已停止的测试容器 |

安全门禁、历史输入验证、共享镜像构建输入同步及 Windows 备份任务入口仍在 [tools/](../../tools/) 根目录。

## 配置、数据与维护（需选定部署及其私有配置）

| 脚本 | 何时使用、检查或产出什么 |
|---|---|
| [prepare_java_deployment.py](../../backend/scripts/prepare_java_deployment.py) | 新安装时拆分服务凭据；升级使用专用参数 |
| [initialize_agent_storage.py](../../backend/scripts/initialize_agent_storage.py) | 一次性显式初始化新 Agent 独立数据库或准备迁移 pending，不自动重置 |
| [provision_agent_database.py](../../backend/scripts/provision_agent_database.py) | 明确管理、运行、迁移三份DSN的独立数据库与角色、版本化schema |
| [inspect_legacy_index_source.py](../../backend/scripts/inspect_legacy_index_source.py) | 旧版驱动离线取证第一份冻结clone、真实原代际身份/完整摘要 |
| [export_legacy_index.py](../../backend/scripts/export_legacy_index.py) | 旧版驱动在第二份字节相同clone逐集合复核与私有bundle |
| [import_legacy_index.py](../../backend/scripts/import_legacy_index.py) | 新版明确pending隔离库、Java权威双读、完整原向量和删除版本 |
| [migrate_agent_ledgers.py](../../backend/scripts/migrate_agent_ledgers.py) | 旧两类SQLite账本只读迁入，核原用量/未知/费率与固定配额 |
| [finalize_legacy_storage.py](../../backend/scripts/finalize_legacy_storage.py) | 独立完整reconcile inspect/owner批准SHA后原子激活，需再验真实Java |
| [prepare_agent_campaign.py](../../backend/scripts/prepare_agent_campaign.py) | 仅显式建立/复核隔离PG验收预算或评测campaign，无供应商请求 |
| [backup_agent_database.py](../../backend/scripts/backup_agent_database.py) | v3成套备份内真实Agent独立库13表二进制/序列/身份/角色复核，不单独自动覆盖日常 |
| [deployment_assets.py](../../backend/scripts/deployment_assets.py) | 备份工具共用模块，读取 Docker 实际挂载、数据库与清单 |
| [backup_database.py](../../backend/scripts/backup_database.py) | 备份和恢复共用的 PostgreSQL 客户端模块，按 Java 实际连接配置选择目标 |
| [backup_java_deployment.py](../../backend/scripts/backup_java_deployment.py) | 维护窗口停止写入后，归档实际 Java 与适用新 Agent 数据库、文件和必要私有配置 |
| [restore_java_backup.py](../../backend/scripts/restore_java_backup.py) | 有成套备份时，恢复到隔离数据库与文件目录 |
| [check_backup_retention.py](../../backend/scripts/check_backup_retention.py) | 已有备份时检查清单并提出保留建议 |
| [enroll_dataset.py](../../backend/scripts/enroll_dataset.py) | 既有数据首次登记，核对停止写入的挂载与备份 |
| [existing_data_rehearsal.py](../../backend/scripts/existing_data_rehearsal.py) | 有私有备份时准备升级与回滚克隆演练 |
| [automated_maintenance.py](../../backend/scripts/automated_maintenance.py) | 检查指定项目的维护配置；执行备份或恢复调度需维护窗口 |
| [openai_check.py](../../backend/scripts/openai_check.py) | 检查官方模型访问；显式 `--live` 时用持久预算验证文本、视觉和 Embedding |
| [rag_migrate.py](../../backend/scripts/rag_migrate.py) | 管理员预览／续跑分代重建，旧索引保留 |
| [storage_objects.py](../../backend/scripts/storage_objects.py) | 成套快照导出 S3 文件及恢复后克隆库位置映射 |
| [restic_archive.py](../../backend/scripts/restic_archive.py) | 使用 restic 0.19.1 加密归档已校验备份，恢复到新目录 |
| [prepare_external_alerts.py](../../backend/scripts/prepare_external_alerts.py) | 生成私有 Alertmanager 邮件／Webhook 配置，不实际发送 |
| [public_edge_acceptance.py](../../backend/scripts/public_edge_acceptance.py) | 专用隔离栈验证 HTTPS、可信代理、CSRF、限流和告警投递故障恢复 |

## 构建与契约（按 Dockerfile 或契约更新流程调用）

| 脚本 | 何时使用、检查或产出什么 |
|---|---|
| [check_public_contract.py](../../backend/scripts/check_public_contract.py) | 离线核对公开运营接口、Java 请求和响应字段以及 OpenAPI 格式 |
| [export_internal_contracts.py](../../backend/scripts/export_internal_contracts.py) | 内部模型变更时，导出受版本控制的接口 schema |
| [install_runtime_security_patches.py](../../backend/scripts/install_runtime_security_patches.py) | 构建 Debian 镜像时，安装固定版本及哈希的安全修补 |
| [restrict_runtime_tools.py](../../backend/scripts/restrict_runtime_tools.py) | 构建时限制 CLI，并在检查模式核对运行能力 |

## 隔离环境与 HTTP 验收（需要专用测试账户、服务或夹具）

| 脚本 | 何时使用、检查或产出什么 |
|---|---|
| [validation_server.py](../../backend/scripts/fixtures/validation_server.py) | 离线验证栈的 HTTP 供应商夹具 |
| [validation_research_provider.py](../../backend/scripts/fixtures/validation_research_provider.py) | 浏览器验证栈的离线检索与问答夹具 |
| [optimization_seed_admin.py](../../backend/scripts/optimization_seed_admin.py) | 初始化隔离夹具专用的合成管理员 |
| [smoke_http.py](../../backend/scripts/smoke_http.py) | 经 Nginx 验证合成上传与入口边界 |
| [java_api_contract_smoke.py](../../backend/scripts/java_api_contract_smoke.py) | 验证 Java 账号与偏好接口 |
| [java_knowledge_smoke.py](../../backend/scripts/java_knowledge_smoke.py) | 使用解析与索引夹具验证资料审核生命周期 |
| [java_fault_smoke.py](../../backend/scripts/java_fault_smoke.py) | 注入跨服务故障，检查隔离栈的错误行为 |
| [lifecycle_smoke.py](../../backend/scripts/lifecycle_smoke.py) | 重启测试容器，检查任务生命周期 |
| [business_benchmark.py](../../backend/scripts/business_benchmark.py) | 运行完整 HTTP 业务契约评测 |
| [assistant_proposal_acceptance.py](../../backend/scripts/assistant_proposal_acceptance.py) | 验证助手提案从生成到确认的 HTTP 流程 |
| [route_recovery_acceptance.py](../../backend/scripts/route_recovery_acceptance.py) | 仅在全新 trip-validation 隔离栈运行。启动前设置 VALIDATION_ROUTE_PAUSE_SECONDS=30，按 CI 配置测试内部凭据及 ROUTE_RECOVERY_BROWSER=1。脚本会中断并重启隔离 Agent，验证路线复用和页面读回 |
| [final_acceptance.py](../../backend/scripts/final_acceptance.py) | 用真实 Java 和 PostgreSQL 验证角色权限与规划流程 |
| [final_scenarios.py](../../backend/scripts/final_scenarios.py) | 通过业务 HTTP 验证核心规划场景，供应商使用离线夹具 |
| [final_fault_acceptance.py](../../backend/scripts/final_fault_acceptance.py) | 检查故障下的任务生命周期和授权 |
| [java_recovery_drill.py](../../backend/scripts/java_recovery_drill.py) | 将测试数据库与上传文件恢复到独立容器 |
| [performance_drill.py](../../backend/scripts/performance_drill.py) | 在验证栈做有上限的负载与依赖故障演练 |

## 真实供应商验证（需独立授权、可用凭据和调用预算）

| 脚本 | 何时使用、检查或产出什么 |
|---|---|
| [check_amap_mcp.py](../../backend/scripts/check_amap_mcp.py) | 单独探测高德 MCP 连通性 |
| [live_model_sample.py](../../backend/scripts/live_model_sample.py) | 调用真实供应商生成有界样本，无 Java 业务写入 |
| [live_project_acceptance.py](../../backend/scripts/live_project_acceptance.py) | 通过已部署的 Java 到 Agent 链路做有界 HTTP 验收 |
| [final_live_acceptance.py](../../backend/scripts/final_live_acceptance.py) | 在既有持久验收批次内继续真实供应商抽样 |

真实验收使用隔离部署和合成账号。为 `live_project_acceptance.py` 显式传入 `--base-url`，依次执行 `--stage plan` 和 `--stage proposal`。同一批次复用仓库外受保护的 `--private-dir`，按阶段指定 `--output`，禁止将状态、原始行程或未脱敏报告上传。提交响应丢失时保持原请求和幂等键，确认已生效时仅复核新版本及重复确认冲突。

固定批次读取 Java 实际采用的 `FINAL_RUN_ID`，未设置时使用 `FINAL_ACCEPTANCE_RUN_ID`。样本须按指纹和阶段预注册，每阶段最多两个工作流。文本、嵌入、高德及 Token 预留分别受 12、40、120、800000 的上限和更低的配置或持久额度约束。Token 预留与实际消耗分别记录。固定批次只验证 REST，MCP 需要在获准的独立环境验证。

两个脚本将 `workflow_passed` 与 `quality_passed` 分开。规划和改排需结果完整且规则通过，降级会保留流程证据并返回非零退出码。固定批次的 `readback` 只验证持久化，质量字段为 null。固定批次的 `research` 使用 `/api/research/answer`，可能产生模型费用。仅检索请调用 `/api/research/retrieve`。生成次数、引文与原文支持检查无法证明语义正确或供应商实际计费，需另核调用账本、引用及回答质量。若未收到生成响应，不自动重复付费请求。

## 离线评测与证据（使用指定数据集或账本）

| 脚本 | 何时使用、检查或产出什么 |
|---|---|
| [time_window_benchmark.py](../../backend/app/evals/time_window_benchmark.py) | 用合成排程输入比较时间窗口求解结果 |
| [prepare_blind_review.py](../../backend/scripts/prepare_blind_review.py) | 从离线样本制作待人工评分的评审表 |

## 监控与通知（需要对应监控配置）

| 脚本 | 何时使用、检查或产出什么 |
|---|---|
| [edge_notification_fixture.py](../../backend/scripts/fixtures/edge_notification_fixture.py) | 公开边缘隔离验收专用通知接收端，由 deploy/compose/validation/public-edge-validation.yml 调用 |
| [notification_receiver.py](../../backend/scripts/fixtures/notification_receiver.py) | 验证环境专用的有界通知记录端点 |
| [notification_smoke.py](../../backend/scripts/notification_smoke.py) | 停止测试后端，检查 Prometheus 到本地接收端的告警链路 |
| [operational_alert_receiver.py](../../backend/scripts/operational_alert_receiver.py) | 单机部署的持久化本地告警收件箱 |

## 历史批次

2026 年 10 月的优化栈已退役。其状态汇总、接口对照、故障演练及一次性留出集验收仅适用于当时的环境。查阅[历史覆盖范围](../evidence/optimization-20261026/scope-summary.md)和[旧版脚本](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.3.2/backend/scripts)可追溯当时的验证方式。现行开发与发布使用[贡献指南](../../CONTRIBUTING.md)指定的隔离流程。
