# 贡献指南

欢迎提交问题、文档修正和代码改动。功能缺陷请在 [Issues](https://github.com/WangJinyangX/langchain-trip-planner/issues) 中说明复现步骤、预期结果、实际结果和版本；安全问题使用[私密漏洞报告](SECURITY.md)。

修改 Agent 前可沿[请求、排程与检索流程](docs/architecture/planning.md)定位模块和回归范围。

## 开发环境

仓库使用 Java 21 和 Node.js 22；Agent 镜像及 CI 使用 Python 3.13.18，宿主开发建议使用同一 Python 3.13 系列。仅运行首次部署配置生成器时支持 Python 3.11+。Docker Compose 用于 PostgreSQL、Mailpit、S3Mock 及完整浏览器集成测试。Agent 的 PostgreSQL/pgvector 存储测试使用实际 PostgreSQL 17.12、pgvector 1.0.0 和明确的独立合成数据库、角色，普通纯单测与真实 SQL 往返需区别报告。CI 的准确版本与执行顺序见 [ci.yml](.github/workflows/ci.yml)。

以下命令在 Windows 的 PowerShell 7 中从仓库根目录执行。Agent 依赖请安装到新的 Python 3.13 虚拟环境。按改动安装对应依赖，浏览器回归需要同时安装 Python 和前端依赖。Agent 安装还需 C 编译器与 Python 开发头文件，Windows 使用 VS 的 x64 Native Tools 命令行。请使用下方安装器完成 [Pillow 原生扩展回移](backend/security/pillow-backport/README.md)，已有环境也要执行。

```powershell
python backend/install_requirements.py
if ($LASTEXITCODE) { throw 'Python 依赖安装失败' }
Push-Location frontend
try { npm ci } finally { Pop-Location }
if ($LASTEXITCODE) { throw '前端依赖安装失败' }
```

## 宿主开发启动顺序

在独立开发目录使用三个终端。先用 `docker compose -p trip-dev -f deploy/compose/validation/public-validation.yml build postgres mailpit s3mock` 构建数据库、邮件和对象存储测试服务，再用 `docker compose -p trip-dev -f deploy/compose/validation/public-validation.yml up -d --wait` 启动开发依赖。其中 PostgreSQL 地址为 `localhost:15439`，库名和用户均为 `trip`。不要复用日常数据库、上传或向量目录。测试环境使用的 `TEST_*` 变量不会配置应用进程。

1. **Java**　在开发终端设置 `JDBC_DATABASE_URL=jdbc:postgresql://localhost:15439/trip`、`POSTGRES_USER=trip`、`POSTGRES_PASSWORD=isolated-test-only`、`AGENT_URL=http://127.0.0.1:9001`。为 `JWT_SECRET_KEY` 和 `INTERNAL_SERVICE_KEY` 分别生成至少 32 字节的随机值，`UPLOAD_DIR` 指向独立空目录。进入 `business-backend` 执行 `.\mvnw.cmd spring-boot:run`，等待 `http://127.0.0.1:9000/readyz` 就绪。
2. **Agent**　在另一终端只共享上述 `INTERNAL_SERVICE_KEY`，设置 `BUSINESS_URL=http://127.0.0.1:9000`、独立的 `DATA_DIR` 和旧目录身份保护所需的 `CHROMA_DIR`。仅使用离线不含检索的流程时显式设置 `RAG_ENABLED=false`；真实 PostgreSQL/pgvector 检索须先按 [Agent 存储手册](docs/operations/agent-postgresql-storage.md) 建立独立数据集、运行 DSN 与活动索引，不传入管理/迁移凭据或日常业务凭据。需要真实调用时在开发用 `backend/.env` 配置模型和 Agent 直接读取的 `AMAP_API_KEY`，Java 的 REST Key 在 Java 进程配置。进入 `backend` 执行 `python -m uvicorn app.agent_api.main:app --host 127.0.0.1 --port 9001 --workers 1`，检查 `http://127.0.0.1:9001/readyz`。
3. **Vue**　在 `frontend` 执行 `npm run dev`，打开 `http://localhost:5173`。留空 `VITE_API_BASE_URL` 时，Vite 将 `/api` 代理到本机 Java。地图 Key 使用 `frontend/.env` 中的 `VITE_AMAP_WEB_JS_KEY`。

结束后逐个停止开发进程，再停止自己启动的测试依赖。需要离线验证完整旅程时，使用下方浏览器回归栈。

## 按改动运行检查

### Python 和契约

先在 `backend/` 按改动选择测试。例如，规划流程可执行 `python -m pytest -q -rs tests/agents tests/planning`，检索使用 `tests/retrieval`，服务接口使用 `tests/api tests/contracts`。运行时、运维和集成用例分别在 `tests/runtime`、`tests/operations`、`tests/integration`。回到仓库根目录检查完整套件和 Java 控制器对应的公开契约。

```powershell
Push-Location backend
try { python -m pytest -q -rs } finally { Pop-Location }
if ($LASTEXITCODE) { throw 'pytest 失败' }
python backend/scripts/check_public_contract.py
if ($LASTEXITCODE) { throw '公开契约检查失败' }
```

pytest 配置会替换模型和地图凭据、隔离运行目录，默认不调用付费供应商。部分 Docker、restic、真实 PostgreSQL 集成用例按环境条件跳过，报告中需列出跳过项及原因。真实 PG 合成测试必须具备精确独立 nonce/data marker/role/loopback 专用库（包括初始、历史导入与最终激活），不从日常数据库获得连接或表数据。

### Java 和 PostgreSQL

单元测试、依赖扫描和 CodeQL 编译都使用 Maven Wrapper。本仓使用 `only-script`，首次安装 Maven 需要 JDK（含 `javac`）。脚本下载 Maven 3.10.3 ZIP 并校验 `distributionSha256Sum`。升级时使用 `org.apache.maven.plugins:maven-wrapper-plugin:3.4.0:wrapper`，显式指定 `-Dtype=only-script`、`-Dmaven`、`-DdistributionUrl` 和 `-DdistributionSha256Sum` 的值。对照 Apache 发布的校验值，验证两个脚本在空缓存下能安装正确的发行包并拒绝校验不符的下载。分别核查发行包自带的库、实际加载的插件依赖和容器构建器。

检查构建依赖时，在 `business-backend` 用 Wrapper 分别执行 `dependency:tree -Dverbose` 和 `dependency:resolve-plugins`。前者包含应用和测试依赖，后者在 3.11.0 还会解析父 POM 的 `pluginManagement`，包括本次未执行的插件。结合实际构建核对插件及 Surefire Provider 加载的组件，另验生成 SBOM 的 CycloneDX 和采集依赖树的插件自身。插件的依赖版本在 `pom.xml` 的插件配置中管理，变更后比较应用依赖树和 SBOM 的组件、许可及依赖关系。

Java 改动使用仓库的 Maven Wrapper。只运行单元测试时，可不设置 `TEST_DATABASE_URL`；账号、任务、权限、存储及迁移改动还需运行 PostgreSQL 集成测试。预算集成测试刻意保留每次运行的用量记录，要求空数据库。停止开发栈后，用新的 Compose 项目启动测试依赖。复用停止的容器仍会读到上次的账本。执行前确认本机 15439、11025、18025、19190 端口可用。

```powershell
$testProject = 'trip-contrib-' + [guid]::NewGuid().ToString('N')
$deps = @('-p', $testProject, '-f', 'deploy/compose/validation/public-validation.yml')
try {
  docker compose @deps up -d --build --wait
  if ($LASTEXITCODE) { throw '测试依赖未就绪' }
  docker compose @deps exec -T mailpit /mailpit readyz
  if ($LASTEXITCODE) { throw 'Mailpit 未就绪' }
  $env:TEST_DATABASE_URL = 'jdbc:postgresql://localhost:15439/trip'
  $env:TEST_DATABASE_PASSWORD = 'isolated-test-only'
  $env:TEST_MAILPIT_URL = 'http://127.0.0.1:18025'
  $env:TEST_SMTP_PORT = '11025'
  $env:TEST_S3_ENDPOINT = 'http://127.0.0.1:19190'
  Push-Location business-backend
  try { .\mvnw.cmd -B -ntp test } finally { Pop-Location }
  if ($LASTEXITCODE) { throw 'Java 测试失败' }
} finally {
  docker compose @deps stop
  if ($LASTEXITCODE) { Write-Warning "请核查 $testProject 的停止状态" }
}
```

Linux 使用 `sh mvnw -B -ntp test`。测试数据库仅存放合成数据，与日常部署分离。按改动可用 `-Dtest=类名` 缩小范围。上述命令停止服务后保留现场。保存必要的日志和用量记录，再用 `docker compose @deps ps -a` 核对本次随机项目。确认不再需要恢复后，在同一终端执行 `docker compose @deps down --volumes --rmi local`。该操作会永久移除这组测试容器、网络、卷和项目构建的镜像，不能用在日常项目上。

### 前端类型检查和构建

```powershell
Push-Location frontend
try { npm run build } finally { Pop-Location }
if ($LASTEXITCODE) { throw '前端构建失败' }
```

### 浏览器回归

按 [CI](.github/workflows/ci.yml) 分两组运行。普通栈在 `18080` 验证编辑、恢复、权限及管理员流程，`public-operations.spec.ts` 会跳过。第二组在 `18881` 运行该文件，用独立 PostgreSQL 和 `18026` 的 Mailpit 验证公开注册及邮件流程。分别核对两组结果，跳过的用例不计入通过。

使用独立的开发 Docker 环境和支持 `include`、`!override` 的 Compose。确认 15432、19000、18080、15441、19001、18881、18026 端口空闲，`trip-validation-*:latest` 和 `trip-planner-postgres:17.12-pgvector1.0.0` 仅供本机测试构建覆盖。首次安装 Chromium 和构建会联网下载依赖。模型和地图使用离线夹具，无需复制 CI 的 `backend/.env` 配置步骤或启动日常项目。

在新终端激活上述虚拟环境，执行整个代码块。第一组生成合成管理员并将凭据仅注入对应的测试进程，单独运行裸 `npx playwright test` 会缺少管理员。第二组直接使用第一组构建的三份应用镜像。

```powershell
Push-Location frontend
try { npx.cmd playwright install chromium } finally { Pop-Location }
if ($LASTEXITCODE) { throw 'Chromium 安装失败' }
@'
import base64, json, os, secrets, subprocess, sys
from pathlib import Path
import httpx

def run(*args, **options):
    return subprocess.run(args, check=True, **options)

projects = {"trip-validation": "validation", "trip-public-ci": "public-e2e"}
for project in projects:
    for kind in ("container", "network", "volume"):
        label = f"label=com.docker.compose.project={project}"
        flags = "-aq" if kind == "container" else "-q"
        if run("docker", kind, "ls", flags, "--filter", label, capture_output=True).stdout:
            raise SystemExit(f"Existing {project} {kind}, check ownership before starting")

batch = Path(".codex-optimization").resolve() / ("browser-" + secrets.token_hex(8))
admin = batch / "admin.json"
playwright = ["npx.cmd", "playwright", "test", "--config", "playwright.config.ts"]
for project, name in projects.items():
    public = name == "public-e2e"
    url = "http://127.0.0.1:18881" if public else "http://127.0.0.1:18080"
    compose = ["docker", "compose", "-p", project, "-f", f"deploy/compose/validation/{name}.yml"]
    env = dict(os.environ, VALIDATION_AMAP_WEB_JS_KEY="offline-test-key")
    browser = dict(os.environ, E2E_BASE_URL=url)
    if public:
        for service in ("agent", "backend", "frontend"):
            env[f"PUBLIC_VALIDATION_{service.upper()}_IMAGE"] = f"trip-validation-{service}:latest"
        run(*compose, "build", "mailpit", env=env)
        services = ["--no-build"]
        browser.update(PUBLIC_E2E_BASE_URL=url, TEST_MAILPIT_URL="http://127.0.0.1:18026")
        selection = ["public-operations.spec.ts"]
    else:
        env["VALIDATION_ACCOUNT_SECURITY_ENCRYPTION_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()
        services = ["--build", "postgres", "backend", "agent", "frontend"]
        browser.pop("PUBLIC_E2E_BASE_URL", None)
        browser.pop("TEST_MAILPIT_URL", None)
        selection = []
    try:
        run(*compose, "up", "-d", "--wait", "--wait-timeout", "180", *services, env=env)
        with httpx.Client(transport=httpx.HTTPTransport(retries=4), trust_env=False, timeout=20) as client:
            marker = client.get(url + "/api/validation/fixture")
        marker.raise_for_status()
        if marker.json().get("offline_fixture") is not True:
            raise SystemExit("Missing offline fixture")
        if public:
            run(*compose, "exec", "-T", "mailpit", "/mailpit", "readyz", env=env)
        else:
            run(sys.executable, "backend/scripts/optimization_seed_admin.py", "--project", project,
                "--base-url", url, "--output", admin, "--allow-optional-admin-mfa")
            browser.update(json.loads(admin.read_text(encoding="utf-8")))
        run(*playwright, "--output", batch / name, *selection, cwd="frontend", env=browser)
    finally:
        run(*compose, "stop", env=env)
'@ | python -
if ($LASTEXITCODE) { throw '浏览器回归未完成，请检查出错步骤与项目停止状态' }
```

`stop` 保留容器、网络、上传卷和数据库。Java 再测使用新的项目名。浏览器的管理员脚本限定项目名，全新验证前先核对这两个测试项目的归属、挂载和诊断需求，确认测试数据可丢弃后才移除对应容器、网络及测试卷。不要清理日常资源。合成凭据与失败跟踪仅保存在本机 `.codex-optimization/browser-*/`，不要提交或上传，排查完毕后移至回收站。其他隔离场景见[公开部署手册](docs/operations/public-deployment.md#本地隔离验证)。

真实模型、高德、SMTP 或云存储联调单独安排凭据、目标与调用预算。常规测试和文档检查使用离线夹具。

已发布镜像与源码构建入口见 [README](README.md) 和[镜像分发手册](docs/operations/container-distribution.md)。维护者复核已有版本时可运行只读的 [Anonymous published container consumer](.github/workflows/consume-published-containers.yml)：验证工具绑定该次工作流提交，应用源码另从版本 Tag 解引用；不会重新发布镜像。

## 提交改动

- 保持改动集中，说明解决的问题、行为变化、已执行的检查及仍待完成的验证。
- 修改 API 时同步 [接口契约](contracts/README.md)和前端类型；数据库结构通过新增 Flyway 迁移扩展。
- 修改依赖时更新对应锁文件，沿用现有生成流程。安全门禁见 [security.yml](.github/workflows/security.yml)；告警复核规则见[安全复核手册](docs/operations/security-review-policy.md)。
- `.env`、运行配置、数据库、用户原件和未脱敏日志留在私有目录。历史验收原件及其哈希绑定保留原始内容，新结果写入新的批次。

提交前运行 `git diff --check` 并核对改动清单。Pull Request 描述中列出本地结果；CI 运行后检查当前提交对应的结果。

原创贡献沿用项目 [MIT License](LICENSE)。引入第三方代码、补丁或素材时注明来源、版本、修改及适用许可，并按需更新 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。依赖锁文件通过解析器生成，保留平台条件并核对差异；PDF 解析改动还应运行 `backend/tests/api/test_agent_extraction.py`，验证真实 PDF 渲染、输入限制和并发访问。
