# 运行治理与隔离恢复演练

这份手册提供可重复的操作方法，不记录某台机器的运行状态。安装和服务边界见[单机部署](single-host.md)；公网入口、TLS 和通知配置见[公开部署](public-deployment.md)。

## 既有数据升级与回退演练

先确定旧版、新版、测试数据范围和恢复点。使用独立 Compose 项目、空卷及隔离网络，不复用日常卷；邮件、地图、模型等外部渠道不应因恢复演练而产生实际副作用。数据库备份与恢复的具体约束见[数据库迁移手册](java-migration.md#备份和恢复)。

[既有数据演练脚本](../../backend/scripts/existing_data_rehearsal.py)接收 `--backup`、`--output` 和可选的 `--candidate-image`。先检查所选输入、输出、镜像与隔离项目，再决定是否使用 `--execute`。用一个独立副本验证升级，用另一份独立副本验证旧版恢复。比对关键记录、附件可读性与演练前后原环境；能启动容器并不等于数据恢复成功。

## 数据集登记与部署挂载

[数据集登记工具](../../backend/scripts/enroll_dataset.py)检查部署、输入备份与运行目录是否对应；默认只检查，不登记。不要把其他部署的凭据、用户目录、数据库或附件指向当前项目。具体参数和适用场景见[脚本索引](scripts.md)。

## 自动备份与原状态恢复

[维护脚本](../../backend/scripts/automated_maintenance.py)分别提供 `backup` 和 `recover-scheduler`。使用部署者控制、访问受限的备份位置；检查备份前的服务状态以及结束后是否恢复，避免把原本停用的调度器启动。对 v3 双库运行 `backup --execute` 前应核对并传入 `--private-config-dir` 指向实际运行配置目录，缺少必需文件时会在停写前停止。数据库未就绪时不会启动转储。停写后仍会核对实际挂载和配置是否一致。见[备份步骤](final-planning.md#备份迁移与回退)。副本和原件位于同一物理设备时，不能据此宣称已验证异机恢复。不要提交操作日志和真实备份。

### Windows 定时备份

用安装了项目维护依赖的 Python 环境执行。静默任务只接受仓库根目录的 `backups` 及其子目录。请先创建该目录并核对 ACL，所有者为当前用户，仅当前用户、SYSTEM 和 Administrators 拥有完全控制权限。配置目录需与实际部署一致。下面两条命令只预览，分别适用于新任务和已有的静默任务。请按本机路径修改。

```powershell
$pythonw = python -c "import sys; from pathlib import Path; print(Path(sys.executable).with_name('pythonw.exe'))"
.\tools\configure_silent_backup_task.ps1 -PythonPath $pythonw -PrivateConfigDir .\deploy\runtime -BackupRoot '.\backups\daily'
.\tools\configure_silent_backup_task.ps1 -PrivateConfigDir .\deploy\runtime
```

核对预览后，新任务使用 `-Install` 注册。已有 `pythonw.exe` 任务仅在确认后用 `-UpdateExistingAction` 更新执行入口和工作目录。已有配置参数时省略 `-PrivateConfigDir`，脚本拒绝覆盖已指定的目录。不会自行启用已禁用的任务。静默任务先核查本机目录权限，报告保存在备份根目录的 `task-logs` 下。定时备份仍按原策略归档镜像，应按自己的恢复与保留要求管理备份和日志。

## 告警、容量和保留

监控规则在[告警配置](../../deploy/monitoring/alerts.yml)中。先辨别是用户请求失败、积压，还是指标未采集，再采取措施：

| 告警 | 首先检查 |
| --- | --- |
| `TripDraftRateHigh` | 对照同一窗口的规划请求量、草案比例与降级原因。低流量窗口应单独解释。 |
| `TripSyncStalled` | 核对待处理量、最早待处理时间与同步服务是否运行；先确认正常消费，再处理滞留任务。 |
| `TripDiskLow`、`TripDatabaseSizeHigh` | 区分文件系统可用空间与单库体积。索引、WAL、临时文件和其他数据库不会被一个库大小指标完整解释。不要直接删业务卷。 |
| `TripCapacitySamplingUnknown` | 先恢复采样和指标暴露。在有可信样本前，不能把“未知”解释为容量充足。 |
| `TripRagDegraded` | 区分资料检索没有命中、检索服务异常和明确的降级路径，核对用户可见输出是否如实提示。 |

[规则测试](../../deploy/monitoring/alerts.capacity.test.yml)用于核对表达式和告警注释；外部通知还须按[外部告警配置](public-deployment.md#外部告警)核对实际送达和去重。在测试环境使用模拟接收端。调整保留期前，先区分可过期的任务载荷与应保留的业务记录、恢复血缘和审计信息。

## 历史范围与当前验收

[2026 年 10 月的历史范围](../evidence/optimization-20261026/scope-summary.md)不等于当前版本验收。需要判断具体功能或版本时，请查看[验收索引](../evidence/README.md)和目标版本说明。
