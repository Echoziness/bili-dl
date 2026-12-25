# bili-dl

跨平台 B 站视频、音频、字幕与评论下载工具及 Python SDK。支持 Windows、macOS、Linux，提供规范命令行（含 `--json` 机器输出）、轻量中文交互引导菜单，以及零 UI 耦合的 Python SDK。

[![CI](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml/badge.svg)](https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/bili-dl)](https://pypi.org/project/bili-dl/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)](https://github.com/Echoziness/bili-dl/blob/main/LICENSE)

[安装](#安装) · [快速上手](#快速上手) · [常用命令](#常用命令) · [Python SDK](#python-sdk) · [详细使用说明](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md)

## 核心特性

| 能力 | 产出与特性 |
| --- | --- |
| 视频 / 音频 | 进程内 `yt-dlp` 调度 + 隔离临时目录原子发布；支持画质/编码偏好、多 P 选择、Hi-Res FLAC / E-AC-3 / AAC 无损容器整理 |
| 字幕 | WBI 签名请求多轨列表；支持首轨、按语言偏好或全轨导出为 UTF-8 BOM + CRLF SRT |
| 主评论 / 楼中楼 | 原子流式 UTF-8 JSON（`schema_version: 2`）；支持最新/热门排序、数量上限、批量导出与精简/完整字段 |
| 独立会话管理 | 纯扫码登录（`bili-dl auth login`）+ 单一 `0600` `session.json` + 每日自动续期事务，不读取浏览器资料 |
| 统一体验与安全 | 全产物统一 `标题 [BVxxx]` 命名与默认 `skip` 防覆盖；HTTP/HTTPS/SOCKS5 全链路代理；支持 `--json` NDJSON 事件流 |

## 安装

需要 Python 3.11+。推荐使用 pipx 安装到独立环境：

```bash
pipx install bili-dl
bili-dl -V
```

也可在虚拟环境中运行 `python -m pip install bili-dl`。`yt-dlp` 与平台内置 FFmpeg（由 `imageio-ffmpeg` 提供）随依赖自动安装，常见 Windows、macOS、Linux 平台开箱即用；详见[安装与升级](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md#安装与升级)。

## 快速上手

```bash
# 1. 扫码登录（独立 Web 会话，自动启用每日续期检查）
bili-dl auth login

# 2. 快捷下载，或直接运行 bili-dl 打开中文引导菜单
bili-dl BV1Got26ZE5K
bili-dl
```

## 常用命令

| 场景 | 命令 |
| --- | --- |
| 打开交互引导菜单 | `bili-dl`（或 `bili-dl tui`） |
| 快捷下载（视频 + 独立音频） | `bili-dl URL`（等同 `bili-dl download URL`） |
| 仅视频 / 仅音频 / 仅字幕 | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| 多 P 与画质偏好 | `bili-dl download URL -p 1-3 --quality 1080p` |
| 指定语言或全部字幕轨 | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| 覆盖已有文件（默认 skip） | `bili-dl download URL --overwrite`（或 `--conflict rename`） |
| 导出主评论 / 楼中楼 | `bili-dl comments URL --limit 100` / `bili-dl comments URL --root ROOT_ID` |
| 批量下载或批量导评论 | `bili-dl download --batch urls.txt` / `bili-dl comments --batch urls.txt` |
| 账号登录 / 状态 / 退出 | `bili-dl auth login` / `bili-dl auth status` / `bili-dl auth logout` |
| 初始化 / 查看配置 | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| 机器可读 NDJSON 输出 | `bili-dl --json download URL` |

全局选项（`--config`、`--session-dir`、`--proxy`、`--no-color`、`-q/--quiet`、`--json`）在子命令前后均可使用。

## Python SDK

`bili_dl` 提供零 UI 耦合的同步 Python SDK，可直接嵌入脚本、服务端或桌面/Web GUI（配合工作线程与 `CancelToken`）：

```python
from pathlib import Path
from bili_dl import BiliClient, CommentRequest, Credential, MediaMode, MediaRequest

# 方式一：复用本地配置与 session.json
with BiliClient.from_default_config() as client:
    res = client.download_media("BV1Got26ZE5K", MediaRequest(mode=MediaMode.AUDIO))
    print(res.status, res.artifacts)

# 方式二：无状态内存 Credential 注入（零磁盘副作用）
cred = Credential(sessdata="...", bili_jct="...")
with BiliClient(credential=cred, proxy="socks5://127.0.0.1:1080") as client:
    tracks = client.list_subtitles("BV1Got26ZE5K")
    cmt = client.download_comments("BV1Got26ZE5K", CommentRequest(limit=100, output_dir=Path("./out")))
```

## 文档与反馈

- [详细使用说明](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [更新记录](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [问题反馈](https://github.com/Echoziness/bili-dl/issues)
- [开发说明](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [排障记录](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [第三方组件说明](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

本项目使用 [MIT](https://github.com/Echoziness/bili-dl/blob/main/LICENSE) 许可证。
