# Agent 的 Perl YAML 模块核对

2026-12-29，[PR #26 的原始检查](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52487534462)对 Agent 报告两项阻断。复核对象为 Debian 13 amd64 的 `perl-base 5.40.1-6+deb13u1`。这两项均与 Pillow 无关。

[Debian 的 CVE-2026-147836 记录](https://security-tracker.debian.org/tracker/CVE-2026-147836)和 [CVE-2026-147837 记录](https://security-tracker.debian.org/tracker/CVE-2026-147837)仍将 trixie 的源码包列为受影响。[Debian 5.44.0-4 源码补丁集](https://deb.debian.org/debian/pool/main/p/perl/perl_5.44.0-4.debian.tar.xz)中两份修复都作用于 `CPAN/Meta/YAML.pm`。[perl-modules-5.40](https://packages.debian.org/trixie/all/perl-modules-5.40/filelist) 提供该模块，[perl-base](https://packages.debian.org/trixie/amd64/perl-base/filelist) 不提供。单独发行的 YAML::Tiny 也在核对范围内。

对 v0.4.1 正式 Agent 的独立停止容器导出逐项核对，未找到两种模块、Perl 解释器及对应模块提供包。`perl-base.list` 未列入 YAML 模块，运行工具清单与包文件清单摘要均与当前受限镜像的绑定一致。针对 PR 原提交的[隔离比对](https://github.com/WangJinyangX/langchain-trip-planner/actions/runs/52490623767)确认 Debian 和 Python 包名及版本与旧版相同。该比对不替代新镜像实物验收。

保留 dpkg 记录及全等级原始匹配。仅当[镜像策略](../../../.github/security-vendor-remediated.json)中上述两项的发行版、架构、包版本、两个文件的 SHA-256、提供包缺失及模块和解释器路径缺失均与实际镜像一致时，才判定受影响组件不存在。每次构建及最终封装后重新核对。无法证实缺失、实际包或文件改变、新公告均不适用此判断。此结论不代表 Debian 已修复，也不适用于另装 Perl 模块或覆盖挂载的环境。
