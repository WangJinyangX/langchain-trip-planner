# 旅行助手开发指南

本项目面向单机部署。先读 [贡献指南](CONTRIBUTING.md) 和 [接口契约](contracts/README.md)，在仓库根目录执行跨模块命令。

## 从请求跟到结果

- `frontend/` 是 Vue 客户端。浏览器通过 Java API 读写业务数据，不直接连接 Agent。改动分享、改排、替换或日期导航前查看[结果页边界](docs/architecture/result.md)。修改接口时同步契约、前端类型和调用方。
- `business-backend/` 是 Compose 的 `backend`。Spring Boot 负责认证、资源归属、任务生命周期和 PostgreSQL 事务。表结构用新增 Flyway 迁移演进，保留既有迁移。
- `backend/` 是 Compose 的 `agent`。从 `app/agent_api/` 进入 LangGraph，规划节点在 `app/agents/`，排程和检索在 `app/services/`。通过内部服务接口访问业务数据，Java 业务库凭据不传给 Agent。服务进程只挂载自身数据库的低权限运行 DSN，管理和迁移凭据仅用于显式的存储准备与恢复。保持检索范围、嵌入身份和索引兼容。
- 根 `compose.yaml` 提供四服务入口。服务 Dockerfile 跟随各应用，配套镜像及回补材料在 `deploy/docker/`。前端和 Java 复用 trip-alpine 命名构建上下文，单独构建命令见[镜像分发手册](docs/operations/container-distribution.md#单独构建前端和-java-服务)。先查 [构建与编排索引](README.md#构建与编排索引)确定构建上下文和覆盖顺序。发布、生产与[隔离验证](deploy/compose/validation/)配置见 [deploy/compose/](deploy/compose/)，从仓库根目录运行命令。新装先按 [Agent 存储手册](docs/operations/agent-postgresql-storage.md)显式初始化。已有数据先按[单机手册](docs/operations/single-host.md)备份并演练恢复，保留项目名、数据卷和挂载。不要在已有环境运行首次配置流程。

## 验证与交付

1. 在 `backend/` 执行 `python -m pytest -q -rs` 和 `python scripts/check_public_contract.py`。规划改动运行 [CI](.github/workflows/ci.yml) 中的约束、时间窗和 Agent 离线评测。检索改动运行 `python -m app.evals.rag_benchmark --mode offline --output ../.cache/rag-offline.json`。离线 RAG 只核对静态分块、标注和评分，真实向量评测使用[单独准备的索引](docs/operations/agent-evaluation.md#静态知识检索)。隔离测试数据，真实模型和高德调用需另行约定预算。
2. 在 `business-backend/` 用 Maven Wrapper 执行 `test`，按贡献指南设置独立 PostgreSQL、邮件和对象存储依赖。在 `frontend/` 执行 `npm ci`、`npm run build`，交互改动按 CI 运行 Playwright。
3. 在根目录执行 `python -m unittest discover -s tools/tests` 验证交付工具。[工具索引](docs/operations/scripts.md)区分发布、运维和安全检查。进程内离线评测集中在 `backend/app/evals/`，从 `backend/` 用 `python -m app.evals.<模块名>` 运行。隔离验证栈的替身在 `backend/scripts/fixtures/`，使用与编排同一提交的 Agent 镜像。边缘验收使用 `deploy/edge/validation/` 的独立配置。修改部署路径需解析相关 Compose 组合并核对挂载、构建上下文和启动顺序。
4. 核对同一提交的 CI 和 Security gates。遵循[安全复核规则](docs/operations/security-review-policy.md)，保留历史证据，使用新结果复核变化的输入。按[镜像分发手册](docs/operations/container-distribution.md)区分源码、候选包和正式镜像。只提交公开材料，私有配置、运行数据和本地维护记录不得进入交付物。
