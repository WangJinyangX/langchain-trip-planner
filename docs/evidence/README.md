# 验收记录

部分历史审查原件按文件摘要校验，保留了当时的仓库地址。访问其中的 GitHub 链接时，请将仓库路径替换为 `WangJinyangX/langchain-trip-planner`，保留后面的提交、版本或运行编号。

## v0.3.1 部署配置修复

2026-12-14 发布的 [v0.3.1](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.3.1) 对应 [`6a15227`](https://github.com/WangJinyangX/langchain-trip-planner/commit/6a15227a8e3e77e673c2f6d1dfa3e70b6dd3f62e)。本版调整 Agent DNS 解析配置，修正四服务源码部署的地图 Key 传递，并防止升级脚本用空值覆盖已有模型密钥。[镜像摘要与升级步骤](../operations/container-distribution.md#v031-镜像摘要)

| 检查 | 结果与范围 |
| --- | --- |
| [主线 CI](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49267866188) 和[安全检查](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49267866191) | 分别通过 4/4、14/14。 |
| [封装候选验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49267968313) | 三个应用完成镜像扫描及许可与来源核对。Agent 通过 20 个离线业务用例和 21 个故障场景。扫描原始匹配 227 项，其中 89 项为高危或严重，按本版策略复核后阻断项为 0。 |
| [发布附件](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49277554243)和[匿名获取](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/49278513976) | 验证四个附件、三个应用镜像的层与配置，并在断网条件下执行镜像探测。 |

本版未重新调用真实模型或高德服务。下方的行程生成、改排确认与杭州实拍均保留原测试版本和限制。

## v0.3.0 行程助手与界面

[正式发布](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.3.0) · [镜像清单与升级](../operations/container-distribution.md#v030-升级) · [新版界面](../../README.md#界面预览)

| 验收范围 | 结果与边界 |
| --- | --- |
| [中文对话回归](../../backend/tests/agents/test_assistant_intent.py) | 在同一组两天行程用例中，v0.2.5 通过 14/26，v0.3.0 通过 26/26，覆盖 12 条只读、3 条追问和 11 条定位改排日的表达。仅衡量已知用例的分流和日期识别。 |
| [浏览器与整栈 CI](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/48983491097) | 普通环境 89 项浏览器测试通过，专用账号和邮件环境另有 2 项通过。覆盖移动端导航、登录、任务恢复、问答和改排确认。 |
| [安全检查](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/48983491117)与[镜像验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/48983504356) | 安全检查 14/14，封装版 Agent 断网回归 20/20，隔离故障场景 21/21。 |
| [公开获取](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/48989352443) | 四个 Release 附件和三张应用镜像通过匿名校验。首次请求 Release 接口发生 HTTP 错误，单独重跑匿名验收通过。 |

2026-12-12 在隔离环境使用合成账号、真实文本模型和高德服务进行联调。两天行程中，助手先追问日期，重新登录后回复“第二天”，生成的候选方案保留了第一天，确认前原记录不变。另一个单日案例完成确认，重复确认返回 HTTP 409。

联调使用与正式版一致的应用源码，封装镜像另行验收。部分结果为 `degraded`，开放时间、预约及接驳仍需核验。攻略引用检查只验证原句支持。一次知识库景点提取失败，另有一次向量调用缺少用量回执，未据此推算完整费用。

### 杭州一日游运行实拍

2026-12-12 在隔离环境使用 v0.3.0 正式应用镜像和测试账号，调用真实文本模型和高德服务生成行程。浏览器重新登录并从「我的行程」打开已保存的记录，截取[地图和预算](../screenshots/v0.3.0/hangzhou-map.png)、[景点卡片](../screenshots/v0.3.0/hangzhou-attractions.png)和[每日时间轴](../screenshots/v0.3.0/hangzhou-timeline.png)。地图保留高德署名和审图号。

本次只在自由文本中提出优先去花港观鱼和雷峰塔，未设置「必去景点」。实际排入湖滨公园和千年银杏。结果为 `degraded`，部分营业、预约和接驳信息仍待核实。

## 历史版本

- v0.1.7 [南京行程实拍](https://github.com/WangJinyangX/langchain-trip-planner/blob/ea0f37be5e6b384dfa75859eb2d1f8c75a47e138/docs/screenshots/release-v0.1.7/01-fixed-plan.png) · [来源与适用范围](https://github.com/WangJinyangX/langchain-trip-planner/blob/88dbcd717edbf44a1f1e6ff00cfa54eda18b9d71/docs/screenshots/release-v0.1.7/README.md)

- v0.2.5 [行程编辑与恢复](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.2.5)
- v0.2.4 [安全更新](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.2.4)
- v0.2.3 [发布制品、摘要与验证](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/operations/container-distribution.md#v023-的不可变身份) · [模型对照与容器真实验收](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/evidence/agent-evaluation-v0.2.3/report.md)

- [v0.1.11 验证与制品身份](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/operations/container-distribution.md#历史版本-v0111-的不可变身份)（历史正式版）。

- [v0.1.6：正常地图、图片、RAG与过期策略修复](https://github.com/WangJinyangX/langchain-trip-planner/blob/ea0f37be5e6b384dfa75859eb2d1f8c75a47e138/docs/evidence/release-v0.1.6-20261112/README.md)（2026-11-12；历史正式版）。

- [v0.1.5：OpenSSL回补、180分钟展示修复、真实链路及公开镜像验收](https://github.com/WangJinyangX/langchain-trip-planner/blob/2648d33576c987294facc7b797bbcea74af2214e/docs/evidence/release-v0.1.5-20261112/README.md)（2026-11-12；历史正式版）。

按主题查找对应批次。结果适用于记录中的提交、环境与样本；当前版本的验证入口见 [CI](../../.github/workflows/ci.yml)。

## 业务功能与交付

- [v0.1.4 安全修复、公开镜像与离线整栈验收（2026-11-11）](https://github.com/WangJinyangX/langchain-trip-planner/blob/2648d33576c987294facc7b797bbcea74af2214e/docs/evidence/release-v0.1.4-20261111/README.md)
- [v0.1.3 公开应用镜像交付（2026-11-09）](https://github.com/WangJinyangX/langchain-trip-planner/blob/46dca1d2e8e2a45995134bb0f0600ae924c6de2d/docs/evidence/release-v0.1.3-20261109/README.md)
- [v0.1.2 独立景点、餐饮接驳与退出修复（2026-11-08）](https://github.com/WangJinyangX/langchain-trip-planner/blob/0314f0cee61943f1ae5676f90331e0871eb11f51/docs/evidence/release-v0.1.2-20261108/README.md)
- [v0.1.1 补丁发布与真实 API 复测（2026-11-08）](https://github.com/WangJinyangX/langchain-trip-planner/blob/225908f9410a14ceb8460b13c638f79d0a8c144f/docs/evidence/release-v0.1.1-20261108/README.md)
- [排程说明与默认恢复续排修复（2026-11-08）](https://github.com/WangJinyangX/langchain-trip-planner/blob/225908f9410a14ceb8460b13c638f79d0a8c144f/docs/evidence/schedule-fix-20261108/README.md)
- [公开运营与 OpenAI 接入（2026-11-07）](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/public-operations-20261107/report.md)
- [java-migration](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/java-migration/README.md)
- [assistant-proposal-20260928](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/assistant-proposal-20260928/report.md)
- [functional-20260929](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/functional-20260929/report.md)
- [final-planning-20261020](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/final-planning-20261020/README.md)
- [refactor-20261011](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/refactor-20261011/report.md)

## 评测与真实供应商采样

- [acceptance-20260923](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/acceptance-20260923/report.md)
- [live-project-20260929](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/live-project-20260929/report.md)
- [real-model-20260929](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/real-model-20260929/report.md)
- [performance-current](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/performance-current/report.md)
- [improvement-20261025](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/improvement-20261025/README.md)

## 运行治理与安全

- [optimization-20261026](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/optimization-20261026/planning-handoff.md)
- [security-remediation-20261030](https://github.com/WangJinyangX/langchain-trip-planner/tree/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/security-remediation-20261030)
- [source-bound-review-20261030](https://github.com/WangJinyangX/langchain-trip-planner/tree/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/source-bound-review-20261030)
- [single-host-20261031](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/single-host-20261031/README.md)
- [native-gettext-20261031](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/native-gettext-20261031/README.md)
- [SQLite 安全升级与结果页照片改动的 CodeQL 复核](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/sqlite-photos-20261105/codeql-source-review.json)
- [基础格式整理后的四语言 CodeQL 复核](https://github.com/WangJinyangX/langchain-trip-planner/blob/81963dd5bdb3aeb37aa6d59d2ec4d9d7e7f9fc46/docs/evidence/format-review-20261105/codeql-source-review.json)
