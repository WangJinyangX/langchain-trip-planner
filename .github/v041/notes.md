# AI 旅行规划助手 v0.4.1

修复切换改排提案时，旧行程的延迟刷新可能覆盖当前内容或清除待确认状态的问题。请在提交前核对当前行程和待确认改动。等待导出核验时开始编辑会取消该次导出并保留草稿。保存请求返回前不能再次编辑；保存冲突时不会清除本地草稿。此前已保存的行程可从历史记录重新打开。

结果页可按日期查询景点间的高德步行路线。地图显示实际拐点、总里程和预计耗时，缺少完整轨迹时仅保留景点位置。日期切换、编辑或路线过期后需重新查询。[查看上海实拍](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/docs/screenshots/v0.4.1/shanghai-walk-desktop.png)。

修复多日行程在展开第 11 天时地图切换到第 2 天的问题。地点详情查询遇到用户额度限制时明确提示并停止请求。规划流保留额度错误，避免单个账号用尽额度触发共享熔断。

修复餐厅候选只按距离截断可能遗漏可安排早餐的真实地点的问题。在原有候选上限内保留各所需餐次可用的不同地点，尽量保留已选方案；没有可信候选或明确营业事实时仍如实标注待核实，不新增供应商请求。

公开资料研究现在保留高德动态知识条目的实际稳定索引身份，引用结果可核对到对应知识块；遇来源或既有身份冲突不会自动补写。原文本支持校验、公开检索范围和私有历史隔离仍保留。

Windows 静默备份会向维护任务传递双库私有配置目录，并在停服前检查必备文件。已配置的任务请按[维护说明](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/README.md)核对工作目录、解释器和实际配置。

默认 Compose 文件改名为 `compose.yaml`。请同步更新自定义启动命令的 `-f` 参数，保留已有项目名、配置、挂载和数据卷。Java 与前端共用 `deploy/docker` 下的构建材料，单独构建时请按镜像分发手册传入命名上下文。

候选封装与正式镜像推广使用相同的版本核对。只读取两份公开 Compose 配置，在临时目录渲染，无需准备或读取日常部署凭据；实际安装仍须按下文配置服务。构建使用的固定 Curl 参考配方仅在官方原地址返回 502、503 或 504 时，从同一不可变 Git 对象的官方接口获取；原 SHA-256、Git blob、发行包摘要及签名仍须全部匹配，不更换来源或依赖版本。

本版沿用 v0.4.0 的 Java 与 Agent 双库、向量模型和存储格式。已有部署应先停写、备份双库与上传，完成隔离恢复及回退验证后再切换镜像。更早的版本请先阅读[存储迁移与回退](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/docs/operations/agent-postgresql-storage.md)。下方初始化命令仅适用于空数据集。

[北京行程实拍和已知限制](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/docs/evidence/README.md#北京一日游与改排) · [核对四份附件与 GHCR 镜像](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/docs/operations/container-distribution.md)

## 已知依赖告警

Pillow 的 [GHSA-rr9w-vmjp-9cg9](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9) 在 Agent 的两个依赖清单中各产生一条中危告警。复核时尚无正式修复版本，当前图片处理未调用受影响的 ImageMath 路径。v0.4.1 仅保留这两条，不代表依赖无风险；正式修复发布或调用路径改变时须重新评估。

## 在 Windows 上使用预构建镜像

使用 Docker Desktop 的 Linux/amd64 容器模式、Git、PowerShell 和 Python 3.11 或更高版本。逐段执行，任何一步失败都应先排查。Linux 目录与文件权限参见[安装文档](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.1/README.md#选择启动方式)。

```powershell
git clone --branch v0.4.1 https://github.com/WangJinyangX/langchain-trip-planner.git
cd langchain-trip-planner
Copy-Item backend/.env.example backend/.env
python -m pip install -c backend/requirements-lock.txt python-dotenv
```

编辑 `backend/.env`，填写 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL_ID` 和 `AMAP_MCP_API_KEY`。真实请求会发送相关输入并可能产生费用。开启 RAG 时需另有兼容的嵌入模型权限。更换供应商请分别核对文本、视觉和嵌入的端点与密钥。浏览器地图可选，使用独立的网页 JS Key。

```powershell
python backend/scripts/prepare_java_deployment.py
$env:BUILD_REVISION = (git rev-parse HEAD).Trim()
```

在新生成的 `deploy/runtime/business.env` 中填写 `AMAP_REST_API_KEY`，保留自动生成的 `JWT_SECRET_KEY`。两项只在此私有文件中维护。

创建根目录 `.env`，已有文件仅补充缺少的变量。

```dotenv
TRIP_VERSION=v0.4.1
APP_PORT=8380
AMAP_WEB_JS_KEY=
```

完成后拉取同一标签的四个镜像，启动 Java 和 PostgreSQL，再初始化新库并启动全部服务。

```powershell
$imageCompose = @('-f', 'compose.yaml', '-f', 'deploy/compose/images.yml')
docker compose @imageCompose config --quiet
docker compose @imageCompose pull postgres backend agent frontend
docker compose @imageCompose up -d --no-build --wait postgres backend
docker compose @imageCompose --profile storage-setup run --rm --no-deps agent-storage-provision
docker compose @imageCompose up -d --no-build --wait
docker compose @imageCompose ps
```

访问 [本地应用](http://127.0.0.1:8380)，注册并登录。试试输入北京一天、必去故宫，查看结果中的时间轴、引用和待核实项目。营业、票价和预约请在出发前自行核实。

停止并保留数据请执行 `docker compose @imageCompose stop`。不要删除持久化卷。
