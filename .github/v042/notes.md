# AI 旅行规划助手 v0.4.2

本版为 Agent 回移 [Pillow 上游 ImageMath 修复](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08)。保留 Pillow 13.0.0 的编解码器，重新编译原生扩展并记录二进制摘要。两份依赖清单中的版本仍会匹配[上游公告](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9)，未忽略或关闭告警。宿主开发者须按[安装说明](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.2/backend/security/pillow-backport/README.md)使用安装器，单独执行 pip 安装上游依赖不含本地回移。

## 升级与回退

v0.4.0 和 v0.4.1 的双库结构、上传、向量模型与计量方式保持不变。请先停止写入，备份双库、上传和实际配置并演练恢复，再按[升级说明](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.2/docs/operations/container-distribution.md#v042-升级与回退)切换同版四个镜像，保留项目名、卷与挂载。已有数据集跳过下方首次初始化步骤。回退到 v0.4.1 会恢复未回移的扩展。更早版本先按[存储手册](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.2/docs/operations/agent-postgresql-storage.md)迁移。

## 在 Windows 上使用预构建镜像

使用 Docker Desktop 的 Linux/amd64 容器模式、Git、PowerShell 和 Python 3.11 或更高版本。逐段执行，任何一步失败都应先排查。Linux 目录与文件权限参见[安装文档](https://github.com/WangJinyangX/langchain-trip-planner/blob/v0.4.2/README.md#选择启动方式)。

```powershell
git clone --branch v0.4.2 https://github.com/WangJinyangX/langchain-trip-planner.git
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
TRIP_VERSION=v0.4.2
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
