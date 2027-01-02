# 验收记录

部分历史审查原件按文件摘要校验，保留了当时的仓库地址。访问其中的 GitHub 链接时，请将仓库路径替换为 `WangJinyangX/langchain-trip-planner`，保留后面的提交、版本或运行编号。

## 单日改排与工具调用

[查看规划、检索及真实请求的验收记录](planning-v0.5.0.md)。[安全复核](security-v0.5.0/README.md)按构建输入、阶段与实际制品分别记录。

## 餐次取舍的离线回放

复用下文 v0.4.1 北京改排的合成输入和已观测路线，按原观测有效期内的时点回放。五个活动包括两个景点和三餐，故宫为必去。20 条活动间有向路线中有 19 条取得供应商时长，另一条及当天起点接驳仍使用估算。原始记录仅在本地保留。

| 同一快照 | 原方案 | 固定早餐的对照 |
| --- | --- | --- |
| 用餐 | 午餐、晚餐 | 早餐、晚餐 |
| 故宫 / 妙应寺白塔开始时间 | 13:18 / 09:30 | 11:32 / 14:55 |
| 当天接驳 / 结束时间 | 177 分钟 / 18:30 | 207 分钟 / 18:30 |
| 预算预留 | 250 元 | 210 元 |

独立枚举全部五项的 120 种顺序，没有同一时窗下的全选解。允许省略可选项后，有 22 个满足排程约束的子序，其中 8 个含早餐。更新前后各回放五次，原方案均未改变。新增对照与独立枚举一致，没有新增地图或模型请求。两种方案仍有餐次缺口，40 元差值不含补餐支出。该回放不能证明商户营业、路线实时可用或其他城市的效果。

[合成回归](../../backend/tests/planning/test_meal_comparison.py)覆盖有向接驳、锁定、无候选、时间不足、证据不足和预算边界。[单日预览](../operations/final-planning.md#未安排的餐次)会重新取数并等待用户确认。

## v0.4.1 正式交付与运行验收

本版应用 Tag 指向 [9bd29819](https://github.com/WangJinyangX/langchain-trip-planner/commit/9bd29819b6fe753fe9b2a185f0b939529f4bc7c9)，四镜像由独立构建控制 [a0c8489](https://github.com/WangJinyangX/langchain-trip-planner/commit/a0c8489ffd825e87026737f9e279a583a70c0839) 绑定封装；[正式 Release](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.4.1) 的附件、校验清单和对应源码先于镜像推广公开。与应用标签分开的构建工具见 [build-tools/v0.4.1](https://github.com/WangJinyangX/langchain-trip-planner/tree/build-tools/v0.4.1/.github/v041)，不会改变正式应用标签。同一正式 Release 已核为 [Latest](https://github.com/WangJinyangX/langchain-trip-planner/releases/latest)，未重新发布或替换四份附件。测试使用合成业务及已有受保护环境，未经证实的外部事实和费用不作完备声明。

| 验收 | 真实结果与边界 |
| --- | --- |
| 源码与 CI | [主线 CI](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52191117256) 四项通过，[Security](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52191117250) 十四项通过；[修复 PR](https://github.com/WangJinyangX/langchain-trip-planner/pull/25) 修复餐厅候选数量截断时不同餐次候选的保留，以及公开动态 POI 引用与已存稳定标识的绑定。原候选的真实缺陷、失败及重新绑定回归分别记录。 |
| 真实规划与改排 | 正式候选使用真实高德和文本模型，自然规划保留早、午、晚三餐，但行程日期超出天气预报范围，质量仍为 degraded（部分条件待核实）。确认改排及重复确认拒绝的业务流程通过；本次改排已取得早餐候选；在用户声明的时间窗与真实接口的有向接驳估时下，按原求解优先级选中的可行方案未安排早餐，最终仍不满足全部质量条件。通用餐饮提示未细分该原因，不能将该结果写成三餐齐全或事实全部核实。合成用户的营业窗、预约声明并非商户官方确认。 |
| 公开知识与其他真实业务 | 正式候选公开动态 POI 检索的返回标识、来源和原文摘录逐项与实际已存索引一致，未新生成答案。较早候选（R9）的真实地图、导出、编辑恢复和付费知识回答文本支持证据，按未受影响的源码与业务边界复用；不声称在本次正式候选重复这些付费调用。Agent 账本原先未知的请求后来按同一请求身份结算，有真实回执；Java 侧完整供应商计量仍未知。未知不当作零费用，应用账本不等于供应商最终发票。 |
| 构建、来源和匿名交付 | [候选封装](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52213804788) 四镜像来源及许可、扫描和隔离启动全部通过；[正式推广和匿名消费者](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52246576520) 确认四份公开附件完整字节、发行源码、四正式镜像配置/有序层、许可及运行命令。未把报告原始发现与阻断判定混为零告警。 |
| 正式本机新装 | 同正式不可变摘要匿名拉取并验证真实运行环境。在禁止外发的隔离网络里，经真实 Agent 容器访问前端 API，完成一次合成普通注册、登录、持久重启与本地读取，无供应商请求。首次资源守卫拒绝继续、其后隔离栈宿主端口连接也曾实际拒绝；最终此门只证明隔离内部正式镜像新装，不能将其写成 Windows 宿主端口新装成功。正常日常宿主入口另行实测。 |
| 双库恢复与本机日常 | 同一个静止旧版冻结点的真实隔离升级恢复、新版重启和受权限约束的既有向量读取已验证，旧版另一个独立恢复证明同样有效；不声称在已升级数据库直接降级。真实日常环境已按正式镜像受保护升级，宿主普通访问、既有检索和原有监控通过，且无新增供应商或邮件请求。原全数据字节比较并非完全相同；独立复核将差异归因为按原 90 天策略正常清理过期终态请求的载荷，原任务身份及非载荷业务字段、其余业务数据和索引核验一致；验收阶段同冻结点备份保有原载荷。此为原政策限定下的受保护数据验收，不宣称全量逐字不变。正式日常以原项目编排另一次直接启动，宿主入口、普通业务及监控复验通过；原保留策略处理后的预期数据与账本一致，并恢复原停止状态。旧 Docker 资源已按项目归属完成定向清退，保留的现役资源受检。 |
| 依赖告警 | 保留 Pillow 一项上游组件公告在两个依赖清单的开放记录，尚未取得官方可兼容修复版本；原始扫描与适用性记录保留。见 [当前安全策略](../operations/security-review-policy.md)。 |

## 北京一日游与改排

[v0.4.0 存储迁移 PR](https://github.com/WangJinyangX/langchain-trip-planner/pull/16) 的业务样例于 2026-12-26 在独立四服务环境完成。使用新数据集、合成账号和真实供应商。应用源码取自 [fe3dcbb](https://github.com/WangJinyangX/langchain-trip-planner/commit/fe3dcbb8f2e9a330c29dee9c77c3aeb7518fa170)。Java 和前端使用该版构建的 JAR 与静态资源，挂载到已有运行镜像。数据库为隔离构建的 PostgreSQL 17.12 和 pgvector 1.0.0。以下结果用于说明业务行为，正式安装和分发以发布清单与对应验收为准。

| 场景 | 观察结果 |
| --- | --- |
| 规划 | 北京一天，必去故宫、避开八达岭。真实文本模型 `gpt-6.1-sol` 一次，输入 2,439、输出 380 个 token。行程保存后与任务结果相同，包含故宫和中国国家博物馆。 |
| 改排 | 一次模型调用，输入 1,753、输出 422 个 token。确认前原件未变，确认后从第 1 版升为第 2 版，重复确认被拒绝。两次索引同步成功。 |
| 结果质量 | 两次均为 `degraded`。保留了故宫，未安排八达岭。营业时间、预约、餐饮和部分路线有信息缺口，景区内步行量无法核实。[时间轴](../screenshots/v0.4.0/beijing-timeline.png)与[待办](../screenshots/v0.4.0/beijing-summary.png)均为确认后重新登录的实拍。 |
| 地图 | 路线检查点中高德 MCP 有 11 次观测和 1 次发送失败。MCP 地点查询、Java 高德 Web 服务公交与天气均取得结果，重复查询返回相同数据且未增加外发预留。Java 步行线路请求另有一次 HTTP 503。 |
| 攻略 | 纯检索返回 5 条证据，未生成回答。询问故宫地址时，第一次生成未通过完整原文匹配，系统返回摘录。明确要求保留完整地址行后，第二条引用与高德资料中的“地址: 景山前街4号”相符，状态为 `supported_excerpt_answer`。校验覆盖引用和文字支持，不能证明实时有效性。 |
| 访问与导出 | 第二个账号无法读取或分享他人行程，也无法撤销他人的分享。匿名链接可访问，撤销后返回 404。浏览器实际生成离线 HTML、PNG 和 4 页 PDF。 |

## v0.3.4 依赖修复与检查范围

[依赖与镜像修复 #14](https://github.com/WangJinyangX/langchain-trip-planner/pull/14) 在 [`f447e09` 的 CI](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51544844104) 通过 4/4 项，在[原安全工作流](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51544844085)通过 14/14 项。合入 [`6d48018`](https://github.com/WangJinyangX/langchain-trip-planner/commit/6d480181e8dbc5952d14759da4f1b1f0c70be4d8) 后，合并提交与上述已验证的 PR 头提交使用同一文件树。Java 的 Spring Boot 从 4.0.9 更新到 4.0.10；浏览器实际锁定的 Axios 从 1.20.0 更新到 1.22.0。Agent 的系统包使用经来源校验的回补重建，见[已安装文件核对](security-20261224/agent-trip7-package-review.json)和[镜像清单复核](security-20261224/agent-trip7-manifest-review.md)。

该 PR 最后一次扫描时，Agent 有 253 条原始匹配；按原有策略逐项检查后，阻断为 0，未修风险接受计数为 0。这不等于扫描器没有报项，也不等于系统没有漏洞。本节记录的是修复分支的结果，不将它当作最终发布镜像、匿名获取、真实模型与高德调用或日常环境升级的证明。v0.3.4 是当时的修复目标，未单独发布。正式制品见[发布列表](https://github.com/WangJinyangX/langchain-trip-planner/releases)。

## v0.3.3 静态知识检索与迁移验收

2026-12-23 正式发布 [v0.3.3](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.3.3)，对应 [`0a09701`](https://github.com/WangJinyangX/langchain-trip-planner/commit/0a09701632bca676bfb6be0bc8ed7d149750227b)。本版整理模块职责、修正 RAG 评测标注与索引准备、删除无调用的照片路径并补充回归。

| 检查 | 结果与范围 |
| --- | --- |
| [主线 CI](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51073083914) 与[安全检查](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51073084041) | CI 4/4、安全工作流 14/14 通过；两条同一 Pillow 公告的开放风险仅为本版接受的例外，不表示已修复或关闭。 |
| [候选验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51226422963) | 含 100 个浏览器用例、21 个故障场景、镜像扫描、许可与来源核对，以及旧 Chroma 索引兼容性复核。早期近似检索异常的具体原因未证实。 |
| 静态知识检索 | 4 城 72 块，修正标注后 40/40 题事实对齐，非真实召回；独立静态索引上真实向量重测 8 题，Recall@3 = 1、MRR@3 = 0.9375，事实覆盖率 = 1；初次查询超时，不将 8 题结果外推为 40 题真实召回。 |
| [附件上传](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51245290084) 与[正式匿名获取](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51246165658) | 核验四个附件、三个应用镜像；首次发布后立即拉取前端返回 not found，第二轮按防覆盖校验成功。 |
| 新装与已有环境 | 四服务隔离新装、七服务已有环境升级，验证登录和账号隔离、真实模型和高德、规划与改排、历史、分享和导出。新装 PostgreSQL 使用[同标签同配方独立构建](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/51246961713)，本机直连 Alpine 构建未跑通。 |

真实调用覆盖实际规划、改排、确认、知识问答及重启复核；仍有 `DATA_UNVERIFIED`、`RAG_NO_MATCH`。无直接证据的问答明确返回 `NO_DIRECT_SUPPORT`，不算有证据回答。外部事实时效、独立语义质量、供应商账单、真实邮件及覆盖式回退未验证。

## v0.3.2 工程交付与运行验收

2026-12-21 前完成 [v0.3.2](https://github.com/WangJinyangX/langchain-trip-planner/releases/tag/v0.3.2) 的独立新装与日常升级验收，对应 [`13f7489`](https://github.com/WangJinyangX/langchain-trip-planner/commit/13f7489dccfef00b7b133faf55d872d22404a86e)。[主线 CI](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/50711525257) 与[安全检查](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/50711525315) 共 18 项通过；[正式附件](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/50733285760) 和[三应用镜像及匿名验收](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/50734085440) 均通过。实际四服务新装与七服务已有环境验证包括真实模型、高德、改排确认、分享撤销、导出、账号隔离与重启。保留网络超时及关键词摘录降级的实际边界，后续真实向量与文本调用复验通过；不承诺营业、预约、交通等供应商事实完整。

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

### v0.3.0 桌面与移动界面

以下截图来自使用合成数据的浏览器测试，首页演示关闭攻略检索的状态。地图不可用时仍可查看每日安排、编辑和导出。

[首页](../screenshots/v0.3.0/home.png) · [手机首页](../screenshots/v0.3.0/mobile-home.png) · [我的行程](../screenshots/v0.3.0/my-trips.png) · [问答与改排](../screenshots/v0.3.0/assistant.png) · [地图不可用](../screenshots/v0.3.0/map-unavailable.png)

### 上海步行路线实拍

2026-12-27，使用 v0.4.1 开发期间的 Java JAR、前端生产构建和更新的 Agent 地图适配器，在 v0.4.0 的运行环境中隔离验证。用测试账号调用高德 MCP 搜索地点，经 Java 手工创建行程，再由 Edge 登录并读取已保存的记录。照片不在本次截图范围，截取时已阻止照片代理请求。路线来自高德 REST，底图由高德 JS SDK 加载。[桌面地图和预算](../screenshots/v0.4.1/shanghai-walk-desktop.png)和[手机地图](../screenshots/v0.4.1/shanghai-walk-mobile.png)保留了高德署名和审图号。

外滩源33 至外滩观景大道 617 米、494 秒，接着到南京路步行街 1,320 米、1,056 秒。两段分别显示 26 和 48 个坐标点。首次核对后在短时缓存有效期内切换到 390 像素宽度，三个标记和完整路径均在视图内。手工计划的检查结果为 `degraded`，餐宿接驳、景区内步行、开放与预约信息仍需核实。这一案例展示手工选点与步行路线，不用于评价生成模型或正式镜像。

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

### 历史证据与当前镜像

v0.3.3 的[旧构建输入清单](optimization-20261026/historical-build-inputs/manifest.json)和原审核摘要保持不变。完整历史检出中的 `python tools/verify_historical_build_inputs.py` 从固定 Git 提交逐项核对 12 个原始文件，不把它们放进新镜像。12 份旧评测输入的[公开归档](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.4.0/docs/evidence/optimization-20261026/historical-build-inputs/evals-results)保留在 v0.4.0，其中标准错误记录已脱敏。两份旧接收器扫描仅保留计数与摘要。使用同一命令加 `--scope receiver` 可从原始 Git 对象重新生成并核对摘要，同时检查原审核、签名说明及历史契约；这些记录不代表当前镜像检查。

## 历史 CodeQL 原件

早期评审的 `predecessor_review` 历史路径以 [v0.4.0 提交](https://github.com/WangJinyangX/langchain-trip-planner/tree/049efbc58b0fa00888fae433f829cc854245e0a4/docs/evidence)为准。下列 SHA-256 对应各组 `source-review.json`，其中列有原始报告的校验值。

- [2026-11-27 的分析原件](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.4.0/docs/evidence/security-20261127/codeql) · `2ab3fa108063cb150c33ff95976543e2a28b26ece698d5f31e2e57d3e6bc5037`
- [v0.1.10 的分析原件](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.4.0/docs/evidence/security-v0.1.10/codeql) · `ff80e778f708434249cf2ca586a0f8ffdaad86ad1eaeff80f023eb19040d5c27`
- [v0.1.11 的分析原件](https://github.com/WangJinyangX/langchain-trip-planner/tree/v0.4.0/docs/evidence/security-v0.1.11/codeql) · `e5500625afeb8baaa4d010a9b5eeda4c4856e0d30b45ffdab2aa48bdd8c3ba4d`

2026 年 10 月的排程基准只覆盖拆分前的三个模块。原始[脚本](https://github.com/WangJinyangX/langchain-trip-planner/blob/e04a5cab5188068dacf572a8918f82b5117658c4/backend/scripts/improvement_benchmark.py)、[数据集](https://github.com/WangJinyangX/langchain-trip-planner/blob/e04a5cab5188068dacf572a8918f82b5117658c4/backend/evals/improvement_cases_20261025.json)和[冻结摘要](https://github.com/WangJinyangX/langchain-trip-planner/blob/e04a5cab5188068dacf572a8918f82b5117658c4/docs/evidence/improvement-20261025/dataset-freeze.json)按固定提交保留。当前回归见[排程说明](../architecture/planning.md)。
