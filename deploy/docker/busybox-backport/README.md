# BusyBox 下游安全回补

此目录为 BusyBox 构建输入的唯一维护入口。前端和 Java 镜像通过名为 trip-alpine 的构建上下文使用相同文件。

运行镜像通过回环 HTTP 地址检查服务就绪状态。下游配置保留 wget 的 HTTP 和 HTTPS 下载。依赖 FTP 或 URL 自动认证的外部维护脚本需要另行调整。

- [CVE-2026-157325](https://www.cve.org/CVERecord?id=CVE-2026-157325) 涉及重定向时自动发送 URL 凭据。关闭 `FEATURE_WGET_AUTHENTICATION` 和 `FEATURE_WGET_FTP`，排除 [wget.c](https://github.com/vda-linux/busybox_mirror/blob/1_37_0/networking/wget.c) 的自动 Basic 认证和 FTP 登录路径。仍能解析 URL 和手动设置请求头。
- [CVE-2026-157324](https://www.cve.org/CVERecord?id=CVE-2026-157324) 涉及 httpd CGI。主程序未编译 httpd 和 CGI，安装时拒绝含 `busybox-extras` 的环境。构建阶段额外安装的 httpd 仅用于回环测试，单独审计。

构建时从动态主程序生成的 `include/autoconf.h` 核对五个开关，保存为 `runtime-features.txt`，随修改后的 busyboxconfig 和 APKBUILD 归档。运行镜像按三包版本、架构、实际 ELF、applet 清单和构建材料逐项核对。上述判断仅适用于符合这些条件的下游构建，扫描原件保留。

基于原 Alpine `busybox 1.37.0-r35` 的精确 aports 提交，先校验原始配方、所有补丁和上游源码，核对配方中 0044 补丁与仓库保存的原件完全一致。Alpine 已采纳 Radoslav Kolev 的修复，不再重复应用。保留原配方测试，四项 wget 检查对构建容器内的回环 HTTP 夹具发起实际请求，构建明确标注的 `1.37.0_p20261230-r0` 下游 APK；没有把未修改的版本号改大冒充修复。

`aports-busybox.tar.gz` 是提交 `6886ccb041fe43c9cf0f1a76ad3d9a1f2a24785c` 的原始 `main/busybox` 归档，共 83,600 字节、86 个原始文件。构建校验 `source.lock` 中的 `APKBUILD_SHA256` 后，从仓库中的归档读取配方。GitHub runner 从 busybox.net 下载源归档反复超时，因此使用 Alpine 3.24 的官方 distfiles 镜像。镜像文件的 SHA-256 与锁中值一致，构建仍执行原配方的 SHA-512 校验和 `abuild verify`。原始配方归档保存在运行时来源记录及对应源码材料中。

只安装原运行镜像已有的 `busybox`、`busybox-binsh`、`ssl_client` 三个包。构建签名私钥留在临时构建阶段，运行镜像不保留该私钥，也不扩大运行时 APK 信任目录。镜像记录修改后的 APKBUILD、源码锁、补丁和包/实际文件摘要，原始漏洞扫描仍保留。包来源与补丁覆盖、实际回归及最终摘要需要单独验收，未完成前不声明归零。

Alpine 3.24 的 [r33](https://github.com/alpinelinux/aports/commit/ed1bc41a7fd88b09bf2cbb32904300b135faa03e) 和 [r34](https://github.com/alpinelinux/aports/commit/6422f83c4def36e87e1f3dab6033284a72f85dae) 分别带入 ash 和 awk 修复。2026-12-18 核对 GitLab 归档的 86 个文件与 [r35](https://github.com/alpinelinux/aports/commit/6886ccb041fe43c9cf0f1a76ad3d9a1f2a24785c) 在 GitHub 镜像中的 Git 对象一致。构建保留这些修复和 r35 的全部补丁。安装前仅接受 r35，仍拒绝含 busybox-extras 的运行环境。

APK 所需的 RFC822 构建身份使用 `Trip Planner downstream build <build@tripplanner.invalid>`；`.invalid` 是保留域名，此处为构建标识，不是支持或漏洞报告邮箱。

原 BusyBox 和 Alpine 配方/补丁按各自原条款分发，BusyBox 为 GPL-2.0-only；项目 MIT 不重新许可这些内容。对应原始源码、完整配方和修改须随实际镜像收集到发布材料。
