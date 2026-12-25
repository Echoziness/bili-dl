<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg" alt="bili-dl — Cross-platform Bilibili media, lossless Hi-Res audio, subtitle & comment-tree toolkit" width="760">
</picture>

<br>

**简体中文** · [English](https://github.com/Echoziness/bili-dl/blob/main/README.en.md)

<p>
  <strong>开箱即用的跨平台 B 站全内容工具箱</strong><br>
  零 UI 同步 Python SDK · 机器友好 NDJSON CLI · 无边框全屏 Textual TUI · 内置 FFmpeg 免配置
</p>

[![PyPI](https://img.shields.io/pypi/v/bili-dl?style=flat-square&logo=pypi&logoColor=white&color=00a1d6)](https://pypi.org/project/bili-dl/)
[![Downloads](https://img.shields.io/pypi/dm/bili-dl?style=flat-square&color=fb7299&label=downloads)](https://pypi.org/project/bili-dl/)
[![CI](https://img.shields.io/github/actions/workflow/status/Echoziness/bili-dl/ci.yml?branch=main&style=flat-square&logo=github&label=CI)](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)

<p>
  <a href="#快速上手">快速上手</a> ·
  <a href="#一套底座三种用法">核心定位</a> ·
  <a href="#工程细节与护城河">工程保障</a> ·
  <a href="#python-sdk">Python SDK</a> ·
  <a href="#常用命令">命令速查</a> ·
  <a href="https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md">完整文档</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download.png">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download-light.png">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-download.png" alt="bili-dl 全屏 Textual TUI 下载与视频解析预览" width="100%">
</picture>

</div>

## 快速上手

需要 Python 3.11+。`yt-dlp` 与平台内置 FFmpeg（经 `imageio-ffmpeg`）随依赖自动安装，Windows、macOS、Linux 开箱即用：

```bash
# 方式一：使用 uvx 零安装即刻体验（推荐）
uvx bili-dl auth login
uvx bili-dl

# 方式二：全局安装命令行工具
pipx install bili-dl          # 或 uv tool install bili-dl

# 方式三：作为 Python SDK 依赖安装
pip install bili-dl
```

拿到任意 B 站链接、BV / AV 号、短链或分享文本后：

```bash
bili-dl                                           # 打开无边框全屏 TUI 工作台（暗色 / 灰调 / 亮色 / 透明 4 套主题）
bili-dl BV1Got26ZE5K                              # 快捷下载视频 + 无损独立音频（默认自动写入标题/UP 主/简介等容器元数据）
bili-dl -a BV1Got26ZE5K                           # 仅提取无损音频（24-bit Hi-Res FLAC 自动精修尾包，保留 AAC 编码延迟）
bili-dl -s --all-subs BV1Got26ZE5K                # WBI 签名导出全部字幕轨（UTF-8 BOM + CRLF SRT，播放器不乱码）
bili-dl comments BV1Got26ZE5K --with-replies      # 导出主评论 + 完整楼中楼回复树 JSON（支持限流护栏与 412 风控中止）
bili-dl --json info BV1Got26ZE5K                  # 机器可读 JSON / NDJSON 输出（适合脚本、CI、数据管道与 AI Agent）
```

## 一套底座，三种用法

`bili-dl` 从底层按分层架构设计，**Core SDK 经 AST 测试强制零 UI 依赖**，CLI 与 TUI 均为平级薄前端，只消费公开 SDK：

| 使用场景 | 入口形态 | 核心特点 |
| --- | --- | --- |
| **终端交互工作台** | `bili-dl` / `bili-dl tui` | 无边框全屏 Textual TUI：4 套校准主题、全屏扫码弹窗、内嵌视频解析预览与一键存封面、批量任务仅重试失败项 |
| **自动化 / 脚本 / AI Agent** | `bili-dl --json <cmd>` | 规范子命令树、stdout 逐行 NDJSON 事件流、明确退出码契约（`0` 成功 / `1` 失败或部分完成 / `2` 参数错误 / `3` 未登录 / `130` 取消） |
| **Python 嵌入 / 二次开发** | `from bili_dl import BiliClient` | 同步无全局状态 Core SDK，内置 `CancelToken`、不可变事件流与可注入 `Credential` / `SessionStore` |

## 工程细节与护城河

- **原子发布与 PCDN 规避**：进程内调用 `yt_dlp.YoutubeDL`，命中 PCDN / MCDN 节点时优先提权 B 站自带的商业 UPOS 备用签名链接（失败自动清理临时目录并回退原始节点一次）；全部写入先落同卷隔离临时目录，校验通过后原子替换，中断绝不写坏旧文件；默认 `skip` 防覆盖，`all` 模式下已有本地视频直接复用提取音频。
- **无损 Hi-Res 音频与原生容器元数据**：全程单遍 `-c:a copy -f mp4 -movflags +faststart` 无损封装，内置有边界 ISO BMFF 盒解析，专为 24-bit Hi-Res FLAC 恢复被编辑列表隐藏的尾包，同时完整保留 E-AC-3 与 AAC 编码延迟；默认零重编码嵌入 `title` / `artist` / `album` / `date` / `genre` / `description` / `comment` 元数据（支持 `--no-metadata` 关闭）。
- **评论完整回复树、WBI 字幕与工具箱**：支持主评论、指定楼中楼与 `--with-replies` 完整回复树流式原子导出（`schema_version: 2`，自动去重、跳过零回复、遇 412 风控立即中止）；字幕经 WBI 签名导出；内置 `info` 元数据解析与 `cover` 高清封面提取工具。
- **隔离扫码会话与隐私安全**：纯扫码登录，凭证与四步原子每日自动续期状态统一保存在单一 `0600` 文件 `session.json`（跨进程锁保护）；`yt-dlp` 经内存 `CookieJar` 域隔离注入，磁盘不留明文 Netscape Cookie；短链、字幕 CDN 与封面 CDN 严格不携带 Cookie；统一基于 `httpx[socks]` 支持 HTTP / HTTPS / SOCKS4 / SOCKS5 与显式直连（`--proxy ""`）。

<details>
<summary><strong>查看更多界面与快捷键</strong>：评论回复树导出（灰调主题）与 TUI 键位速查</summary>

<br>

<p align="center">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-comments.png" alt="bili-dl 评论与完整回复树导出界面（灰调主题）" width="100%">
</p>

| 快捷键 | 功能 |
| --- | --- |
| `1` – `6` | 切换视图（下载 / 评论 / 批量 / 工具 / 账号 / 设置） |
| `Ctrl+T` | 循环切换 4 套校准主题（暗色 / 灰调 / 亮色 / 透明） |
| `Ctrl+L` | 展开 / 收起实时活动日志抽屉 |
| `Esc` | 取消当前进行中的任务或关闭弹窗 |
| `F1` / `?` | 打开快捷键与使用帮助 |
| `Ctrl+Q` | 退出应用 |

</details>

## Python SDK

`BiliClient` 零 UI 耦合、无全局可变状态，可直接嵌入脚本、数据管道、AI Agent 工具，或置于异步 TUI / 桌面 GUI / Web 服务的工作线程中运行：

```python
from pathlib import Path
from bili_dl import (
    BiliClient,
    CancelToken,
    CommentRequest,
    Credential,
    MediaMode,
    MediaRequest,
    QualityPreference,
)

# 方式一：复用本地 config.toml 与 session.json（含每日自动续期）
cancel = CancelToken()
with BiliClient.from_default_config() as client:
    res = client.download_media(
        "BV1Got26ZE5K",
        MediaRequest(mode=MediaMode.ALL, quality=QualityPreference.FHD_1080),
        on_event=lambda ev: print(ev.to_dict()),
        cancel=cancel,
    )
    print(res.status, res.artifacts)

# 方式二：无状态内存 Credential 注入（零磁盘副作用，适合服务与自动化）
cred = Credential(sessdata="...", bili_jct="...")
with BiliClient(credential=cred, proxy="socks5://127.0.0.1:1080") as client:
    meta = client.resolve_video("BV1Got26ZE5K")
    cmt = client.download_comments(
        "BV1Got26ZE5K",
        CommentRequest(limit=100, with_replies=True, reply_limit=20, output_dir=Path("./out")),
    )
```

## 常用命令

| 场景 | 命令 |
| --- | --- |
| 打开全屏 TUI 工作台 | `bili-dl`（或 `bili-dl tui`） |
| 快捷下载（视频 + 无损独立音频） | `bili-dl URL`（等同 `bili-dl download URL`） |
| 仅视频 / 仅音频 / 仅字幕 | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| 多 P 与画质 / 编码偏好 | `bili-dl download URL -p 1-3 --quality 1080p --vcodec hevc` |
| 指定语言或全部字幕轨 | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| 解析视频元信息 / 提取高清封面 | `bili-dl info URL` / `bili-dl cover URL` |
| 自定义相对命名模板与冲突策略 | `bili-dl download URL --template "{title} [{bvid}]/{title}" --overwrite` |
| 导出主评论 / 完整回复树 / 楼中楼 | `bili-dl comments URL --limit 100` / `--with-replies` / `--root ROOT_ID` |
| 批量下载或批量导评论 | `bili-dl download --batch urls.txt` / `bili-dl comments --batch urls.txt` |
| 账号登录 / 状态 / 退出 | `bili-dl auth login` / `bili-dl auth status` / `bili-dl auth logout` |
| 初始化 / 查看配置 | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| 机器可读 NDJSON 输出 | `bili-dl --json download URL` |

全局选项（`--config`、`--session-dir`、`--proxy`、`--no-color`、`-q/--quiet`、`--json`）在子命令前后均可使用。

## 文档与许可

- [详细使用说明](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [从 0.5.x 升级到 1.0](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#从-05x-升级到-10) · [更新记录](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [问题反馈](https://github.com/Echoziness/bili-dl/issues)
- [开发说明](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [排障记录](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [第三方组件说明](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

本项目基于 [MIT License](https://github.com/Echoziness/bili-dl/blob/main/LICENSE) 开源。
