# 安全政策

## 报告漏洞

请使用 GitHub 的 [Report a vulnerability](https://github.com/WangJinyangX/langchain-trip-planner/security/advisories/new) 私密报告安全问题，该仓库已启用此入口。普通功能缺陷使用 Issues。

报告请包含受影响的提交或版本、部署方式、最小复现步骤、影响范围及脱敏日志。有修复建议或补丁时可一并提供。请使用自己的隔离环境和测试账号复现，公开讨论前先移除密钥、Cookie、令牌和用户数据。

如果凭据已经泄露，先在对应平台撤销并轮换，再提交脱敏报告。删除公开文本后，泄露的旧凭据仍须撤销。

## 维护范围

当前修复面向 `main` 分支，旧版本升级到当前维护版本后复验。项目由个人维护，报告进度和修复安排通过 GitHub 私密讨论沟通。

[安全工作流](.github/workflows/security.yml)检查密钥、依赖、CodeQL 和实际运行镜像；已审告警保留其适用条件，相关代码或组件变化后重新复核，规则见[安全复核手册](docs/operations/security-review-policy.md)。部署者按[公开部署手册](docs/operations/public-deployment.md)配置 HTTPS、私有凭据、最小权限及备份，并完成所选外部平台的联调。

本地与 CI 的镜像清单检查只读取停止状态的容器。检查结束或异常退出时清理本次创建的容器和临时导出，保留清单、摘要及资源状态。显式借用的容器保持原状。进程被强制终止或 Docker 不可用时，先核对报告目录中 `trip-security-inventory-*-resource.json` 的名称、标签和 Docker 实际状态，再按完整 ID 处理遗留对象。

GitHub Actions 的安全制品仅保留本次提交、扫描类别、计数和摘要，不分发容器根文件系统、源码副本或原始扫描报告。CodeQL 结果仍由 GitHub 原生代码扫描接收。失败任务可以留下脱敏诊断，但诊断不能替代安全检查或作为发布批准。
