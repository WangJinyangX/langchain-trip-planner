# Agent 中 Perl 模块的适用性核对

2027-01-01 核对 Debian 13 amd64 的 `perl-base 5.40.1-6+deb13u1`。Debian 的 [Perl 源码包记录](https://security-tracker.debian.org/tracker/source-package/perl)仍将 trixie 对应版本列为受影响。以下公告涉及的模块均由 [perl-modules-5.40](https://packages.debian.org/trixie/all/perl-modules-5.40/filelist) 提供，在 [perl-base 文件清单](https://packages.debian.org/trixie/amd64/perl-base/filelist) 中均未找到。

| 受影响模块 | CVE-2026 编号 |
| --- | --- |
| JSON::PP | 118860、118861、118862、118863、118864、160812、160813 |
| Net::FTP | 140091、160808 |
| Net::NNTP | 160809 |
| Net::SMTP | 160810 |
| Net::Config | 161207 |
| Net::Cmd | 93469 |
| Time::Local | 162488 |

[镜像复核规则](../../../.github/security-vendor-remediated.json)逐条链接 Debian 公告。原始命中必须保留。仅当实际 Agent 镜像的包版本、架构、`perl-base.list` 和受限工具清单摘要都相符，且未安装解释器、模块提供包或对应模块文件时，才可对这组命中作组件缺失判定。单独分发的 JSON::PP、libnet 和 Time::Local 也在核对范围内。

上游文件清单只说明 Debian 的拆包方式。每次交付仍须检查实际文件系统，缺少任一项证据均保留阻断。此判断只适用于满足上述条件的 Agent 运行镜像，原始基底、编译阶段与其他镜像分别核对。
