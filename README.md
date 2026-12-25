# bili-dl

面向终端用户、自动化工作流与 Python 开发者的跨平台 B 站媒体与内容工具箱——以**零 UI 耦合的 Python Core SDK** 为底座，提供**可脚本化 CLI（支持 `--json` NDJSON）** 与**基于 Textual 的全屏交互工作台 (TUI)**，支持 Windows、macOS、Linux。

[![CI](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml/badge.svg)](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/bili-dl)](https://pypi.org/project/bili-dl/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)

[产品定位](#一套底座三种用法) · [核心设计](#核心能力与工程保障) · [安装](#安装) · [快速上手](#快速上手) · [Python SDK](#python-sdk) · [常用命令](#常用命令) · [从 0.5.x 升级](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#从-05x-升级到-10)

## 一套底座，三种用法

| 使用场景 | 入口形态 | 特点 |
| --- | --- | --- |
| **日常下载与保存** | `bili-dl <URL>` / `bili-dl` | `pipx install bili-dl` 开箱即用（随依赖自带 `yt-dlp` 与内置 FFmpeg）；快捷直达命令 + 全屏响应式 Textual TUI 工作台 |
| **自动化 / 脚本 / Agent** | `bili-dl --json <cmd>` | 规范子命令树、stdout 结构化 NDJSON 事件流、明确退出码契约（`0`/`1`/`2`/`3`/`130`）、默认 `skip` 与原子落盘 |
| **Python 应用 / GUI 集成** | `from bili_dl import BiliClient` | 同步无全局状态 Core SDK（AST 测试强制零 UI 依赖），提供 `CancelToken`、结构化事件流与可注入 `Credential` / `SessionStore` |

## 核心能力与工程保障

- **原子发布，不写坏文件**：采用进程内 `yt_dlp.YoutubeDL`（自动规避 PCDN/MCDN 节点并支持失败回退），全产物先落同卷隔离临时目录，自动通过 `-c copy` 写入标题/UP 主/发布日期/简介等容器原生元数据并校验通过后再原子替换目标文件；默认 `skip` 防覆盖，`all` 模式下已有本地视频直接复用提取音频免重下；后处理失败准确返回 `PARTIAL`（退出码 `1`）。
- **无损高规格音轨护城河**：音频提取与容器整理全程 `-c:a copy -f mp4 -movflags +faststart` 单遍无损重封装，内置有边界 ISO BMFF 盒解析，专为 Hi-Res FLAC 恢复被编辑列表隐藏的尾包，同时完整保留 E-AC-3 与 AAC 编码延迟。
- **隔离扫码会话，不碰浏览器资料**：纯扫码登录（`bili-dl auth login`），凭证与每日自动续期事务统一存入单一 `0600` 原子 `session.json`（跨进程锁保护）；`yt-dlp` 仅经内存 `CookieJar` 域隔离注入，磁盘不留明文 Netscape Cookie 文件。
- **原生字幕、评论与实用工具**：字幕经 WBI 签名请求 `/x/player/wbi/v2`，支持首轨、语言优先级或 `--all-subs` 导出为 UTF-8 BOM + CRLF SRT；评论支持主评论、指定楼中楼与 `--with-replies` 完整回复树流式原子导出 UTF-8 JSON（`schema_version: 2`）；内置 `info` 元数据解析与 `cover` 高清封面提取小工具。
- **全链路代理与隐私隔离**：基于 `httpx[socks]` 统一支持 HTTP / HTTPS / SOCKS4 / SOCKS5 与显式直连（`proxy=""`）；`b23.tv` 短链解析与字幕 CDN 请求严格不携带登录 Cookie。

## 安装

需要 Python 3.11+。作为命令行工具推荐使用 pipx 安装到独立环境：

```bash
pipx install bili-dl
bili-dl -V
```

作为 Python SDK 集成或项目依赖安装：

```bash
pip install bili-dl
```

`yt-dlp` 与平台内置 FFmpeg（经 `imageio-ffmpeg`）随依赖自动安装，常见 Windows、macOS、Linux 平台开箱即用；详见[安装与升级](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#安装与升级)。

## 快速上手

```bash
# 1. 扫码登录（独立 Web 会话，自动启用每日续期检查）
bili-dl auth login

# 2. 快捷下载（视频 + 无损独立音频），或直接运行 bili-dl 打开全屏 TUI 工作台
bili-dl BV1Got26ZE5K
bili-dl

# 3. 机器可读 NDJSON 输出（适合脚本、CI 或 Agent 编排）
bili-dl --json download BV1Got26ZE5K -a
```

## Python SDK

`BiliClient` 零 UI 耦合、无全局可变状态，可直接嵌入脚本、后端任务，或放入异步 TUI / 桌面 GUI / Web 服务的工作线程运行：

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

# 方式一：复用本地 config.toml 与 session.json（含自动续期）
cancel = CancelToken()
with BiliClient.from_default_config() as client:
    res = client.download_media(
        "BV1Got26ZE5K",
        MediaRequest(mode=MediaMode.ALL, quality=QualityPreference.FHD_1080),
        on_event=lambda ev: print(ev.to_dict()),
        cancel=cancel,
    )
    print(res.status, res.artifacts)

# 方式二：无状态内存 Credential 注入（零磁盘副作用，适合服务/脚本）
cred = Credential(sessdata="...", bili_jct="...")
with BiliClient(credential=cred, proxy="socks5://127.0.0.1:1080") as client:
    tracks = client.list_subtitles("BV1Got26ZE5K")
    cmt = client.download_comments(
        "BV1Got26ZE5K",
        CommentRequest(limit=100, output_dir=Path("./out")),
    )
```

## 常用命令

| 场景 | 命令 |
| --- | --- |
| 打开全屏 TUI 工作台 | `bili-dl`（或 `bili-dl tui`） |
| 快捷下载（视频 + 独立音频） | `bili-dl URL`（等同 `bili-dl download URL`） |
| 仅视频 / 仅音频 / 仅字幕 | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| 多 P 与画质/编码偏好 | `bili-dl download URL -p 1-3 --quality 1080p --vcodec hevc` |
| 指定语言或全部字幕轨 | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| 解析视频元信息 / 提取高清封面 | `bili-dl info URL` / `bili-dl cover URL` |
| 自定义相对命名模板与冲突策略 | `bili-dl download URL --template "{title} [{bvid}]/{title}" --overwrite` |
| 导出主评论 / 完整回复树 / 楼中楼 | `bili-dl comments URL --limit 100` / `--with-replies` / `--root ROOT_ID` |
| 批量下载或批量导评论 | `bili-dl download --batch urls.txt` / `bili-dl comments --batch urls.txt` |
| 账号登录 / 状态 / 退出 | `bili-dl auth login` / `bili-dl auth status` / `bili-dl auth logout` |
| 初始化 / 查看配置 | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| 机器可读 NDJSON 输出 | `bili-dl --json download URL` |

全局选项（`--config`、`--session-dir`、`--proxy`、`--no-color`、`-q/--quiet`、`--json`）在子命令前后均可使用。

## 文档与反馈

- [详细使用说明](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [从 0.5.x 升级到 1.0](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#从-05x-升级到-10) · [更新记录](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [问题反馈](https://github.com/Echoziness/bili-dl/issues)
- [开发说明](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [排障记录](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [第三方组件说明](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

本项目使用 [MIT](https://github.com/Echoziness/bili-dl/blob/main/LICENSE) 许可证。
