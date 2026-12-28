# 从规划请求到可执行行程

## 入口和状态

浏览器通过 Java 提交任务。Java 管理账号、记录归属、版本、配额、任务领取和事务，内部请求按[跨服务契约](../../contracts/README.md)进入 Python。遇到任务取消、超时或恢复问题，先分清 Java 任务状态与 Agent 已保存的检查点。Java 的提交、恢复和调度共享同步锁、执行槽位与活动任务表，排查时同时检查 [TaskService](../../business-backend/src/main/java/com/tripplanner/domain/TaskService.java) 的事务回调与工作线程。

从 [MultiAgentTripPlanner](../../backend/app/agents/trip_planner_agent.py) 的 `plan_trip` 开始，沿 [GraphState](../../backend/app/agents/state.py) 看各节点返回的字段。图由 [graph.py](../../backend/app/agents/graph.py) 构建。

```mermaid
flowchart LR
    S[请求] --> A[景点]
    S --> W[天气]
    S --> H[住宿]
    S --> M[餐饮]
    A --> R[检索上下文]
    A & W & H & M & R --> G[逐日生成]
    G --> P[可信候选补全]
    P --> T[时间窗与质量检查]
```

- 数据节点在 [data_nodes.py](../../backend/app/agents/data_nodes.py)。检索依赖景点候选，生成等待五个节点全部完成。检查阶段进度和首个模型响应时，区分并行采集、单日模型调用和结果解析。
- [day_generation.py](../../backend/app/agents/day_generation.py) 读取检查点、传递剩余时间、预留调用预算并消费模型流。[day_completion.py](../../backend/app/agents/day_completion.py) 按候选 ID 回填事实，处理必去地点、用餐和降级。模型输出的自由文本不能确立地点身份。[candidates.py](../../backend/app/agents/candidates.py) 的餐厅候选先按 POI 去重及距离排序；超过八个时，先在期望餐次之间分配不同餐厅 POI；同等餐次覆盖情况下优先已知兼容营业窗，未知营业窗仍可作为待核候选而不作确认；再按原距离顺序补足上限。保留候选并不保证全部餐次可行，时间窗和有向接驳约束仍可能使某餐无法排入行程。
- [revision.py](../../backend/app/agents/revision.py) 只生成指定日。Java 管理预览、确认和记录版本。排查锁定活动丢失时还要跟进 `protect_revision` 与最终约束检查。

## 时间窗和路线

[planning_constraints.py](../../backend/app/services/planning_constraints.py) 负责计划级收尾和质量信息。[time_planner.py](../../backend/app/services/time_planner.py) 在总时间预算下协调逐日求解，持久化路线观察并检查恢复条件。四个模块分工如下。

| 模块 | 排查的问题 |
| --- | --- |
| [constraints](../../backend/app/services/scheduling/constraints.py) | 日期范围、承诺和锁定活动、观察有效期、改排范围 |
| [routes](../../backend/app/services/scheduling/routes.py) | 端点、交通方式、缓存键、实际查询、未核实的路线 |
| [hotels](../../backend/app/services/scheduling/hotels.py) | 前夜住宿、次日出发衔接、可调整的推荐酒店 |
| [solver](../../backend/app/services/scheduling/solver.py) | 候选节点、CP-SAT 求解、时间轴和不可行原因 |

路线观察的来源和有效期沿用 [route_facts.py](../../backend/app/services/route_facts.py)。恢复检查点不延长观察寿命。有限候选集合不可行与事实不足需要分别展示。

## 检索与隔离

[RagService](../../backend/app/services/rag_service.py) 加载本地知识，校验嵌入身份、集合和活动索引。保持原模型、维度与持久化目录，重建走专用流程。

- [embeddings.py](../../backend/app/services/retrieval/embeddings.py) 区分查询与索引预算，核验向量维度。重建预估使用相同的嵌入批量上限。
- [indexing.py](../../backend/app/services/retrieval/indexing.py) 管理历史、公开文档和城市候选的写入。生成向量后，在锁内确认索引代次再发布。
- [hybrid_search.py](../../backend/app/services/retrieval/hybrid_search.py) 按城市合并关键词和向量结果，使用倒数排名融合。历史检索限定用户 ID，返回上下文前经业务接口核验可见性。嵌入不可用时检查降级记录，不能把词法命中当作向量命中。

## 回归入口

进入 `backend/` 后运行 `python -m pytest -q tests/agents tests/planning tests/retrieval`。完整回归还包括 `api`、`contracts`、`runtime`、`operations` 和 `integration`。共享夹具和测试隔离设置从 `tests/conftest.py` 加载。按[贡献指南](../../CONTRIBUTING.md)和 [CI](../../.github/workflows/ci.yml) 运行四组离线评测。离线用例验证流程与给定事实下的行为，真实服务质量需要另行评估。
