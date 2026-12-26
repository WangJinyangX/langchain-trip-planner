# Agent PostgreSQL / pgvector 存储与迁移

本手册适用于采用独立 Agent PostgreSQL 数据库的工程版本。现有正式部署仍以其已发布标签和实际验收为准；未通过完整发布、数据恢复及日常运行验收的制品不能替换正式运行环境。

## 设计与数据边界

同一套 PostgreSQL 17.12 服务承载两个独立逻辑数据库：Java 业务数据库与 `trip_agent`。后者包含 pgvector 1.0.0、独立版本化 schema、知识与历史索引代次、活动指针、向量和召回元数据、索引命令与删除记录，以及显式启用的验收调用预算和评测用量账本。Java 仍是业务身份、记录版本与可见性的权威来源；Agent 每次检索均按实际 Java 权限筛选。原有上传文件、业务数据、非数据库运行文件及已保存的原环境标识仍须保留。

向量为实际模型输出的 3072 维 FP32 数据，保留原排序 metric 和原始数值、元数据类型、collection 与代次身份；新版本使用准确向量排序并保留原词法及 RRF 策略，不以低维索引或重新调用模型替代迁移。L2 距离与原平方距离仅有排序上的关系，并非数值相等。检索、预算和评测 API 原业务约束仍适用。

正常 Agent 容器仅获得运行 DSN，首次配置生成器为运行和迁移角色分别创建 DSN，并记录数据集身份。一次性初始化服务只读挂载已有的 `postgres.env`，仅在内存中构造管理连接。备份时会核对该文件与实际业务数据库的管理身份。不要通过删除目录、文件或清空数据库重复初始化。原 Chroma 历史工具仅用于隔离迁移，不进入正常运行镜像；完整对应源码仍提供这些工具。历史工具的许可证和依赖不得因不进入新运行 OCI 而丢失。

## 全新安装

Linux 隔离升级时，配置工具会重新收紧私有文件权限。每次运行 `--upgrade-existing` 后、启动一次性初始化服务前，若宿主与镜像用户 UID 不同，请按 [README 文件 ACL 步骤](../../README.md#选择启动方式)对隔离目录的 `postgres.env`、运行和迁移 DSN 及嵌入配置重新单独授予读取权限。核对实际 UID 和目录，日常 Agent 只挂载运行 DSN。

按 [README 两条安装路线](../../README.md#选择启动方式)准备配置，先启动 PostgreSQL 与 Java，再执行一次 `storage-setup` profile 的 `agent-storage-provision`。它会核对 Java 明确允许新建的数据集、专用数据库/角色/版本，然后初始化独立数据库。随后正常四服务启动，Agent 只接收运行 DSN。

已有数据集不能执行全新安装路线。数据库标识和源数据不吻合、缺迁移凭据、或连接身份不正确时必须停止。普通容器启动绝不自行创建或清空数据库。

## 旧版迁移（只在独立恢复环境操作）

1. 确认原版本、容器、挂载、数据库、数据集、索引实际 metric、模型身份、实际历史账本和所有必要数据。完成原版完整备份及独立恢复；冻结全部 Java 与 Agent 写者，保留原部署及回退材料。跨独立数据库没有共同事务；必须有真实维护窗口，不可假定双读意味着全局阻塞写入。
2. 对旧数据库、Chroma、索引命令、可选调用预算和评测账本取得同一冻结时点的隔离副本、完整身份与校验值。Chroma 旧驱动打开副本可能改变该副本；不得打开原数据。准备两个事前字节完全一致、与冻结源 tree SHA 相同的独立 clone，分别用于实际取证和导出。用旧版本驱动运行 `scripts.inspect_legacy_index_source`，读取第一份 clone 的实际 collection/metric/原向量/有序摘要，以实际 Java 数据集及稳定 revision 快照绑定。活动/构建代按实际原 manifest 核模型身份，每个保留代必须有明确对应 collection 的真实历史 manifest 及原 SHA，不得从当前模型猜测。独立取证输出保留私有证据 SHA。若原账本不存在，只能记录实际缺失，不得造历史记录。
3. 在旧版依赖环境启用明确的离线导出命令 `scripts.export_legacy_index`，使用 `--private-root`、`--frozen-clone`、`--evidence`、`--evidence-sha256`、`--command-ledger`、`--output`，对第二个原字节相同 clone 生成私有 bundle，原工具严格核第一次取证的实际行数、原向量内容和顺序摘要。保存确切 SHA、原字段/向量/行数及集合顺序证据。两次真实读取不符则停，不能猜测或重建冒充原向量。所有旧内容都保留于私有环境，不进入发布资产或日志。
4. 用新版本专用迁移环境准备 `legacy_pending` 独立数据库，确认目标没有业务写入。用新版本的 `scripts.import_legacy_index --confirm-isolated-write-free-window` 依据精确私有 bundle/SHA、目标数据集及专用迁移 DSN，执行完整索引迁入；旧源不改动，命令缺失/版本冲突/Java 权威漂移拒不激活。
5. 明确列出各旧计量账本是否存在；从独立无 WAL/SHM/rollback journal 的冻结 SQLite 副本，用 `scripts.migrate_agent_ledgers` 及预核 SHA 的私有 plan 导入。原记录顺序、金额、未知用量、费率及原配额必须复现；两账本同事务，重复相同导入不二次扣额，冲突失败。
6. 独立审阅 `scripts.finalize_legacy_storage --mode inspect --confirm-isolated-write-free-window` 生成的私有收据和真实源/目标差异。用完全相同源、目标与经独立审阅的收据 SHA，才允许 `--mode activate --reviewed-receipt-sha256` 在同一 PostgreSQL 事务中写入验收凭据并切换至 `legacy_verified`。必须在最终 Java 确认后且 `ready_for_start=true` 时才能实际启动新 Agent。失败、身份漂移、未确认状态均不得绕过。
7. 对独立恢复运行全部旧业务对照、索引数量/原向量二进制、权限、跨代删除、防旧备份复活、检索结果、预算、异常恢复和正常重启；完成实际服务验收后才考虑将实际日常切到新版本。真实模型及地图调用需使用合成输入和明确授权的既有业务账号；一般备份、迁移和重启期间不发送真实请求。

完整命令参数从对应版本源中的 `--help` 获取。DSN、旧源 bundle、plan、独立审阅收据使用私有明确路径，不要通过聊天、日志或仓库公开。历史离线工具不作为正常镜像服务启动。外部数据库只沿用已授权支持的部署条件；未独立核验外部 PG/pgvector、TLS 与权限时，不声称新版本支持该外部配置。

## 备份、恢复与回退

Java/Flyway-AgentPG-v3 备份格式包含原业务数据库、文件/对象及完整 Agent 独立数据库的实际 dump 和一致性证据；核对 13 个表、序列、schema、数据集、迁移凭据和二进制行摘要。须冻结所有写者，原业务、Agent 业务进程必须已停写；不兼容旧 v2 的包不能冒充完整新 v3。备份不得自动替换日常环境。恢复到独立新库/卷/网络，重新校准角色与权属，完成全表/向量/账本/原记录精确读回及真正 Agent 启动后再切换。未验证的恢复不删除原副本。

隔离恢复不发布 PostgreSQL 宿主端口。只在克隆专属网络内使用 `isolated-postgres-owner.dsn`。v3 恢复工具借助备份对应的 Agent 镜像校验运行和迁移角色，在私有输出目录的 `agent-roles/` 下分别写入 `agent-restored-runtime.dsn` 与 `agent-restored-migration.dsn`。运行服务只挂载前者。原生 Linux 上用户 UID 与镜像不同且非 root 时，预先确认 `setfacl` 可用、目录支持 ACL。脚本以镜像内的 appuser 对克隆执行只读登录。角色验证通过后，仍需启动隔离 Agent 并验收检索与权限。

回退时保留新旧数据库的隔离。新版本已经产生正常业务写入后，不直接降级或重新播放旧索引；必要时按原版完整冷备恢复到独立环境、评估新期间的真实数据，再作明确决策。未完成实际日常升级、再次冷启动、读回与回退窗口验证，不能清退唯一旧数据。不要使用 `docker compose down -v` 处理普通故障。

[容器分发](container-distribution.md) · [单机运行](single-host.md) · [评测](agent-evaluation.md) · [脚本索引](scripts.md)
