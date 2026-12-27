# 第三方组件与许可证

bili-dl 自身代码继续使用根目录 [MIT 许可证](../LICENSE)。依赖和独立可执行程序保留各自的许可证，不由项目 MIT 许可证覆盖。

## 媒体工具

| 组件 | 来源与许可证 | 项目使用方式 |
| --- | --- | --- |
| yt-dlp Python 包 | [源码与 PyPI 包：Unlicense](https://github.com/yt-dlp/yt-dlp#licensing) | pip 安装依赖，在进程内经公开 `yt_dlp.YoutubeDL` API 作为 `--format` 自定义选择器及非标准流兼容层惰性调用（仅 `media/`） |
| imageio-ffmpeg Python 包装层 | [BSD-2-Clause](https://github.com/imageio/imageio-ffmpeg/blob/v0.6.0/LICENSE) | 惰性获取 FFmpeg 程序路径（仅 `media/`） |
| FFmpeg 可执行程序 | [取决于实际构建的 LGPL / GPL 条款](https://ffmpeg.org/legal.html) | 作为独立进程，通过命令行参数和媒体文件完成合并、提取与容器整理 |

imageio-ffmpeg 的 BSD-2-Clause 只描述包装层，不能据此认为其自带 FFmpeg 也是 BSD。2026-10-22 核对的 0.6.0 Windows x64 包内 FFmpeg 7.1 启用 `--enable-gpl --enable-version3`，自身报告 GPLv3 或更高版本。其他平台和未来版本应按实际二进制核对，不根据 Python 包分类推断。

FFmpeg 二进制由 imageio-ffmpeg 的平台 wheel 提供；bili-dl 的 wheel / sdist 声明依赖，不复制或嵌入这些二进制，也不链接 FFmpeg 库。独立程序协作的判断参考 [GNU FAQ 关于程序组合与聚合的说明](https://www.gnu.org/licenses/gpl-faq.en.html#MereAggregation)。

相关来源：

- [imageio-ffmpeg 发布文件](https://pypi.org/project/imageio-ffmpeg/#files)
- [imageio 二进制仓库](https://github.com/imageio/imageio-binaries/tree/master/ffmpeg)
- [imageio-ffmpeg 打包脚本](https://github.com/imageio/imageio-ffmpeg/blob/v0.6.0/tasks.py)
- [FFmpeg 源码与下载入口](https://ffmpeg.org/download.html)

如以后自行分发包含 FFmpeg 的安装包、可执行文件集合或容器镜像，需要针对实际构建保留许可证和版权声明，并按适用条款提供对应源码及构建信息。当前通过 pip 声明依赖的交付方式不应与重新打包二进制混为一谈。

### Windows 便携桌面包（GitHub Releases）

`packaging/build_windows.py` 生成的 Windows 免安装便携包（`bili-dl-v*-windows-x64.zip`）在打包阶段**显式排除 `imageio-ffmpeg`**，转而拉取固定版本与 SHA-256 校验的 [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) 纯 LGPL 构建（`win64-lgpl` 单文件 `ffmpeg.exe`，默认优先从本仓库长期非 Latest 归档 Release `deps-ffmpeg-8.1` 拉取并在失败时回退上游地址，自动化校验哈希一致且不包含 `--enable-gpl` / `--enable-nonfree`），并在 `_internal/THIRD-PARTY-LICENSES/` 中附带项目 MIT 许可证、上游 LGPL 许可证原文及构建来源说明（`FFMPEG-SOURCE.txt`）。用户可随时自由替换 `_internal/bin/ffmpeg.exe`。

## 其他 Python 依赖

除上述媒体工具外，bili-dl 声明的运行期依赖（包括 `click`、`cryptography`、`filelock`、`httpx[socks]`、`platformdirs`、`qrcode`、`rich`、`starlette`、`textual`、`uvicorn` 及其传递依赖）以及可选桌面依赖（`[desktop]` 组：`pywebview` 及其 Windows WebView2 桥接依赖）均以各自发行包中的许可证文件和元数据为准，安装时随依赖保留。本页重点记录媒体工具的分层关系，不替代第三方许可证原文。
