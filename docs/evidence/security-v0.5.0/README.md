# v0.5.0 安全复核

## 怎样读检查结果

1. 先核对发布清单里的源码提交、平台和镜像摘要。镜像名称和版本号相同，不能证明运行的是同一份内容。
2. 分开查看扫描器原始命中、发行版回补、组件缺失、执行路径和仍需处理的风险。原始报告保留所有严重级别。上游版本未变的下游回补也会被扫描器命中。
3. 软件包、补丁、加载路径或运行参数变化后重新核验。构建阶段、测试服务和正式运行镜像分别判定。构建工具的未修复问题仍需跟踪，不能据此推断最终镜像存在同一组件。

[复核规则](../../operations/security-review-policy.md)说明了源码和实际制品的校验边界。[分发手册](../../operations/container-distribution.md)说明如何核对镜像与附件。[第三方材料清单](../../../THIRD_PARTY_NOTICES.md)列出许可和源码获取方式。

## 运行组件与适用条件

| 组件 | 复核依据 |
| --- | --- |
| Agent SQLite | [Debian 下游库](../../../backend/security/sqlite-backport/README.md)记录来源、补丁和 ABI 验证。索引和用量账本使用 PostgreSQL。只有运行服务不接受用户提供的 SQLite 文件或 SQL、旧库导出程序未打入服务镜像等前提成立时，才沿用[执行路径判断](../security-v0.4.0/agent-runtime-paths.md)。 |
| Agent OpenSSL | [先前版本](agent-openssl-3.5.10.json)和[本次回补](agent-openssl-december.json)分别绑定软件包和文件摘要。按[构建说明](../../../backend/security/openssl-backport/README.md)核对安装版本、共享库、提供程序和[命令行工具移除记录](agent-native-inventory.json)。 |
| Agent Perl | [模块提供关系](agent-perl-modules.md)列出需要核对的七个模块。包名相同仍需检查当前镜像中的解释器、模块文件、单独提供包和文件清单。 |
| Agent GCC 运行库 | [已审 x86-64 运行范围](agent-gcc-cmse.json)仅核实际运行对象与软件包，Armv8-M CMSE 编译路径不在此运行角色。编译器、构建阶段及其他架构需要独立核对。 |
| 图片处理 | [Pillow 补丁](../../../backend/security/pillow-backport/README.md)需要核实实际安装的原生扩展。版本字符串本身不能证明修复。 |
| Alpine 服务 | [OpenSSL 回补](../../../deploy/docker/openssl-backport/README.md)按签名包、源码锁、配方和安装后摘要复核。每个消费镜像分别检查。[接收器运行库](receiver-musl.json)还需核对实际配置与包集合。 |

## 发布前的 Agent 运行镜像复核

2027 年 1 月 1 日，针对 Debian 13、linux/amd64 的诊断镜像，Grype 0.121.0 使用 06:21 UTC 构建的数据库记录了 284 条原始命中。镜像摘要为 `sha256:46d6bb19dfbc3ba25f558fbeef840a2f46454742a13c4c36f62b6dc0755f4116`。该批次仅验证原生库更新，正式候选和每个发布摘要都要重新核验。

| 判定依据 | 命中条数 |
| --- | ---: |
| 更新至已修复的软件包 | 75 |
| 发行版或下游补丁 | 37 |
| 相关组件缺失 | 142 |
| 服务执行路径不涉及 | 19 |
| 构建配置不涉及 | 10 |
| Python 依赖单独评估 | 1 |

两条 Critical 均属[既有 Perl 复核](../security-20261218/runtime-review.md)，针对 `Module/Load.pm` 核查了 6 个路径和 3 个提供包。新增 14 条 Unknown 对应另一组 Perl 模块，另核 37 个路径和 5 个提供包。两组相关文件和提供包在该实物中均缺失。若运行环境另行安装解释器、模块或挂载可加载的库，需重新评估。

## 工具与扫描范围

应用依赖、构建插件、Maven 发行包自带依赖、Wrapper 生成插件和容器编译器分别核对。构建插件扩展解析可能包含父 POM 中仅声明的插件。对这类命中，须结合实际执行记录、装入的 JAR 摘要、测试 Provider 和制品内依赖判定。单独的生成器扫描不能证明应用依赖通过。

## CodeQL 复核沿革

以下记录绑定各自测量提交及分析结果，不能代替发布提交的成功检查。Java 分析逐项核对位置、规则、严重级别和流向。源码或流向不符时需重新审查。详见[当前源码与分析结果绑定](../../../.github/codeql-context-remediated.json)。

| 变更 | 测量提交 | 复核依据 |
| --- | --- | --- |
| 餐次取舍 | `20d94d21` | [餐次分析](codeql-meals-review.json) |
| 工具调用 | `27c33d19` | [工具分析](codeql-tools-review.json) |
| 单日偏好 | `cc9c5097` | [偏好分析](codeql-revision-review.json) |
| Maven | `e69308b0` | [构建依赖分析](codeql-maven-review.json) |
| 镜像输入 | `39992cb7` | [镜像分析](codeql-container-review.json) |
| 预扣拒绝（早期分支） | `895c0070` | [错误传播与 Java 调用路径](codeql-registration-review.json) |
| SQLite、OpenSSL 与运行环境 | `8d924372` | [原生库与运行检查](codeql-native-review.json) |
| 事件流终态 | `e20488a1` | [流式响应分析](codeql-stream-review.json) |
| 预扣拒绝与流式终态整合 | `e2430988` | [整合分析](codeql-campaign-review.json) |
| 隔离验证与双域名 HTTPS | `03bbd235` | [验证栈分析](codeql-validation-review.json) |
| 部署配置隔离 | `fce3a7b6` | [部署配置隔离分析](codeql-isolation-review.json) |
| Maven Wrapper | `98f3d2ff` | [Maven Wrapper分析](codeql-wrapper-review.json) |
| 用量文案与浏览器回归 | `332370f3` | [用量文案与浏览器回归分析](codeql-usage-review.json) |
| 保餐入场与拒绝 | `2ff94f5f` | [保餐入场与拒绝分析](codeql-meal-entry-review.json) |
| 末句撤回 | `6116ce1f` | [末句撤回分析](codeql-withdrawn-review.json) |

[原生库测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53159370910)、[事件流测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53226367341)、[预扣整合测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53230747745)、[验证栈测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53235951085)、[部署配置隔离测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53249319289)、[Maven Wrapper测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53256949075)、[用量文案与浏览器回归测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53265867824)、[保餐入场与拒绝测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53306029739)、[末句撤回测量](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53320436220)都因原绑定与新源码不一致而拒绝，不能用于直接晋级。各次复核分别与其前一批真实导出比对。保餐与撤回的四语言导出只变更来源信息，Java 的 11 组位置、语义路径和原始轨迹摘要及 44 条流均与前次一致。保餐本次原生指纹均同；撤回的 Java 原生结果集汇总摘要单项不同，其余原生指纹和这些实际导出一致。缺原始 SARIF 时不推断该汇总差异的原因。更新精确源码绑定后仍要求真实正式门禁成功。

## 当前合流后的源码检查与最终制品边界

| 已验证源码范围 | 正式 CI | 正式安全检查 |
| --- | --- | --- |
| 保餐 PR #42 | [4/4](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53310467530) | [14/14](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53310467542) |
| 撤回 PR #43 | [4/4](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53328353293) | [14/14](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53328353235) |
| 监控前的主线 | [4/4](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53338527042) | [14/14](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53338527013) |
| 监控 PR #44 | [4/4](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53338893332) | [14/14](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/53338893329) |

监控 PR 的正式 CI 实际使用运行中的 edge Prometheus 镜像执行两组规则；安全工作流验证重建二进制、接收器回补与隔离 HTTP 关闭协议，并扫描实际镜像 ID。以上是对应源码和 CI 制品的证据。合入后的 `4c5874e6` 主线、最终文档提交及发行候选仍按各自真实检查与实际制品身份核验。最终发布四镜像、全部阶段、对应源码和用户匿名入口验收尚需正式候选证据；历史 284 条诊断、旧镜像摘要和当时数据库均不能代替。这些结论不授权公开推广或生产部署。
