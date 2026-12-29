# Pillow 13.0.0 的 ImageMath 回移

[上游公告](https://github.com/python-pillow/Pillow/security/advisories/GHSA-rr9w-vmjp-9cg9) 指向 13.1.0。2026-12-29 核对时 PyPI 最新正式版为 13.0.0。以 [13.0.0 原始发行包](https://pypi.org/project/pillow/13.0.0/#files) 为基线，保留 [MIT-CMU 许可](LICENSE)、五个头文件与原始目录结构，仅应用 [f1d7ae1](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08) 对 `src/_imagingmath.c` 的生产代码差异。核对 SHA-256 如下。

| 文件 | SHA-256 |
| --- | --- |
| pillow-13.0.0.tar.gz | `cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510` |
| 回移后的 src/_imagingmath.c | `d697d3af7939a965bd9d1d8778b4e5a65d9393cbaa9b74f8146e1f6a3de7d1dc` |

Agent 对上传图片检查格式和尺寸，PDFium 渲染后由 Pillow 编码 PNG，诊断脚本使用 ImageDraw。业务未调用 ImageMath。保留上游版本和依赖锁，版本扫描仍会匹配公告。运行时修复通过单独的原生编译、安装记录和回归测试验证。

## 安装与复验

从仓库根目录在独立 Python 3.13 环境执行下列命令。新装与升级使用同一入口，升级前停止使用该虚拟环境的服务。编译需要对应的 Python 头文件及 C 编译器，Linux 使用 GCC，Windows 使用 VS 的 x64 Native Tools 命令行。直接用 pip 安装依赖清单只能取得上游组件。

```sh
python backend/install_requirements.py
python -m pytest -q backend/tests/runtime/test_pillow_backport.py backend/tests/api/test_agent_extraction.py
```

[安装器](../../install_requirements.py)在 pip 安装后调用 [backport.py](backport.py)，同版本也重新安装扩展，更新 RECORD，并在 pillow-13.0.0.dist-info/IMAGEMATH 中记录上游提交与实际二进制摘要。镜像的 pillow-backport 阶段复用 CPython 构建工具，目标阶段在同一层安装依赖并替换扩展。编解码器与其他库保持原样。安装或测试失败时停止使用该环境。

取得正式修复版后，核对公告、兼容性与实际 wheel，再统一更新锁、构建、测试、来源清单和安全复核，移除本地回移。
