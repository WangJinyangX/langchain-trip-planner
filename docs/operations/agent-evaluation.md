# Agent 评测

业务评测调用 Agent 的生成、改排和攻略问答入口，固定时钟、地图与检索数据，按独立预期检查行程和答案。用例存放在 `backend/evals/agent_cases_v1.json`，包括生成、改排、证据不足、路线与任务异常。CI 保存逐例结果和评分失败项。

## 断网回归

评测时分别核对排队、预扣、实际发出和收到有效结果的次数。排队超时或取消后不再派发，已发生的预扣保留。模型发送前因取消而中止时，已有预扣不能当成供应商实际用量。空输出携带的用量仍归入原尝试。单日结构错误最多纠正一次，两次共用同一截止时间。

报告用 `reservation_counts`、`response_counts`、`unconfirmed_counts` 分列各工具的预扣、收到响应和无法确认的次数，替代原来的 `send_counts`。高德 HTTP 业务错误也有响应，仍按失败记录。模型用量和费用覆盖率以文本和向量的全部预扣 `model_reservations` 为分母，替代 `billed_requests`，未获响应的请求不能据此推断已计费或免费。路线恢复中的 `provider_dispatches` 是防止重复派发的保守预记。

高德 REST 只有首次返回限流业务码时才允许在剩余时间内重试一次，两次分别记账。HTTP 成功但业务失败、MCP 工具返回错误或执行中取消均按地图错误记账。一个工具超时只取消本次调用。单日无住宿、当日无用餐窗口或知识候选已明确排除时，核对相应查询没有发出。跨城住宿和明确换酒店指令需保留查询。

从项目根目录进入 `backend/`，沿用后端测试环境执行。

```powershell
python -m app.evals.constraint_benchmark --output ../evidence/constraints.json
python -m app.evals.time_window_benchmark --output ../evidence/time-windows.json
python -m app.evals.rag_benchmark --mode offline --output ../evidence/rag-retrieval.json
python -m app.evals.agent_benchmark --output ../evidence/agent-evaluation.json
```

### 静态知识检索

内置的 40 道题使用 `travel-rag-static-v1-3`。旧版标注的分块编号已与当前语料错位，不宜与新版比较。离线模式按标注顺序读取实际 Markdown 分块，核对城市、原文和预期事实，只验证标注、评分和报告。离线得分不能用于估算真实召回率。

运行真实向量评测前，准备已验收的独立 Agent PostgreSQL/pgvector 数据库与同一数据集的运行 DSN，确认实际活动知识索引嵌入身份、3072 维、metric 和预算。不要指向日常数据。旧 Chroma 评测证据仅用于历史比较，[存储迁移](agent-postgresql-storage.md)不重新调用模型或随意重建历史。评测会核对 Markdown 分块的数量、编号、来源、城市和全文，空库或资料不匹配时停止，不会替你重建业务历史。查询仅匹配同城静态资料，不调用文本生成模型。默认报告前 3 和前 5 条结果，调整 `--top-k` 后只报告不超过该深度的截止点和指定深度。

```powershell
python -m app.evals.rag_benchmark --mode live --output ../.cache/rag-live.json
```

攻略问答业务用例另行核对答案中的事实、引文支持和资料不足提示。Java 任务、持久化和恢复的入口由现有整栈验证覆盖。对比变更时使用相同的用例、时钟、事实快照和评分版本，保留失败结果。

## 真实模型对照

在隔离环境提供 OpenAI 项目凭据及官方 `LLM_BASE_URL`。准备已经独立授权并初始化的 Agent PostgreSQL 数据集、运行 DSN、价格快照的私有绝对路径。在 `backend/` 下运行 `python -m scripts.prepare_agent_campaign --kind evaluation --campaign <活动标识> --rate-card <价格文件绝对路径> --rate-card-sha256 <已核对的完整摘要> --confirm-isolated-campaign`。请替换尖括号占位符，活动标识和价格文件分别与 `TRIP_EVAL_USAGE_CAMPAIGN`、`TRIP_EVAL_RATE_CARD` 保持一致。重复调用沿用同一标识、同一费用账本，旧 SQLite 账本只经明确历史迁移工具导入。价格快照包含 `as_of` 和 `models`，每个模型的 `input`、`output`、`cached_input`、`cache_write` 均以 USD／百万 Token 计价。先核对适用服务等级和单价。用同一持久账本贯穿诊断、配对和真实入口验收。配额初始化不发送供应商请求；账本或实际费率身份校验失败时不得继续调用。

```powershell
python -m app.evals.agent_benchmark --mode paired --output ../evidence/model-paired.json
```

正式对照在 12 个固定案例上比较 `gpt-6.1-sol` 与 `gpt-6.2-sol`，交替运行顺序，每个模型每例重复两次。用 `--budget-phase diagnostics --case <用例 ID>` 执行单独诊断。输出包含每个案例的操作、响应状态、判分、耗时与供应商用量。中断后用 `--resume` 继续同一个报告和账本，已发送的请求保留原额度和执行状态。配对执行只使用真实文本模型，地图和检索仍用固定数据。正式容器的真实入口另行验收。[配对结果](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/evidence/agent-evaluation-v0.2.3/report.md#模型对照) · [真实容器验收](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/evidence/agent-evaluation-v0.2.3/report.md#真实容器验收)

## 判定与费用

- 硬约束、同城可信 POI、改排保护和引用有据作为关键检查。景点偏好、主观行程节奏、正确降级和最终回答完成度单独报告。样本结果用于本项目的回归和换型决策。公开动态 POI 的稳定引用标识用于追溯已存索引知识块；它不是原文支持、真实世界事实或信息时效的替代指标。
- 账本发送前记录保守额度，供应商响应后记录实际 Token 与可获得的计费明细。请求数、Token 和估算费用分别列出。部分用量缺失时同时报告覆盖率、已知费用小计和缺失请求，单任务完整费用标为未知。推理 Token 采用供应商输出计量，缓存命中按供应商单价核算。
- 发布前结合真实配对结果与小样本上限评估质量、费用和延迟。保存机器可读报告及验收摘要。报告使用合成或公开材料，日志和证据按项目既有凭据处理约定留存。

[v0.2.3 实测与逐题用量](https://github.com/WangJinyangX/langchain-trip-planner/blob/bc0312b6eab2dbf6d60ec1ed28028f41959ea2eb/docs/evidence/agent-evaluation-v0.2.3/report.md)

[OpenAI 价格说明](https://developers.openai.com/api/docs/pricing)
