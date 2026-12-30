<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-dark.svg?v=1.4.8">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg?v=1.4.8">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/banner-light.svg?v=1.4.8" alt="bili-dl — Cross-platform Bilibili toolkit for humans and AI agents" width="760">
</picture>

<h3>面向人与 AI Agent 的跨平台 B 站内容工具箱</h3>

<p>
  检索 · 视频 · 音频 · 字幕 · 封面 · 评论 · 视频文稿<br>
  本地网页端 · 全屏终端界面 · 脚本化 CLI · Python SDK · 内置 FFmpeg 免配置
</p>

<p>
  <a href="https://pypi.org/project/bili-dl/"><img src="https://img.shields.io/pypi/v/bili-dl?style=flat-square&logo=pypi&logoColor=white&color=00a1d6" alt="PyPI"></a>
  <a href="https://pypi.org/project/bili-dl/"><img src="https://img.shields.io/pypi/dm/bili-dl?style=flat-square&color=fb7299&label=downloads" alt="Downloads"></a>
  <a href="https://github.com/Echoziness/bili-dl/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Echoziness/bili-dl/ci.yml?branch=main&style=flat-square&logo=github&label=CI" alt="CI"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+"></a>
  <a href="https://github.com/Echoziness/bili-dl/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square" alt="License: MIT"></a>
</p>

<p>
  <strong>简体中文</strong> · <a href="https://github.com/Echoziness/bili-dl/blob/main/README.en.md">English</a>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="#快速上手">快速上手</a> ·
  <a href="#给人用也给-ai-用">核心能力</a> ·
  <a href="#统一检索与合集归档">统一检索</a> ·
  <a href="#为-ai-与阅读准备的视频文稿模式">视频文稿</a> ·
  <a href="#python-sdk">SDK</a> ·
  <a href="#常用命令">命令</a> ·
  <a href="https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md">文档</a>
</p>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-dark.png?v=3">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-light.png?v=3">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-light.png?v=3" alt="bili-dl 本地网页界面：贴链接自动识别封面、字幕与视/音/文稿一键操作" width="100%">
</picture>

</div>

## 快速上手

### 普通用户：Windows 免安装便携版（推荐）
无需安装 Python 或任何环境，前往 [GitHub Releases](https://github.com/Echoziness/bili-dl/releases/latest) 下载 `bili-dl-v*-windows-x64.zip` → **右键「全部解压缩」** → 双击解压后的 **`bili-dl.exe`** 即可使用（目录内仅保留 `bili-dl.exe`、运行时配置 `bili-dl.exe.config` 与内部目录 `_internal/`，请勿删改，内置免配置 FFmpeg）。

> 首次运行若出现 Windows SmartScreen 提示（开源项目无付费代码签名证书），点击 **「更多信息 → 仍要运行」** 即可。  
> **免费开源提醒**：`bili-dl` 完全免费开源（MIT），唯一官方仓库为 `https://github.com/Echoziness/bili-dl`。

### 开发者与 AI Agent：命令行 / Python 安装
需要 Python 3.11+，FFmpeg 等媒体工具随依赖自动安装，Windows、macOS、Linux 开箱即用：

```bash
# 方式一：无需安装，直接启动本地网页端
uvx bili-dl web

# 方式二：安装为全局工具（支持网页端、终端界面与 CLI）
uv tool install bili-dl       # 或 pipx install bili-dl
# 可选：带独立桌面窗口支持（Windows WebView2）
uv tool install "bili-dl[desktop]"

# 方式三：作为 Python 库安装
pip install bili-dl
```

首次使用可在网页端右上角直接扫码登录，或在终端执行 `bili-dl auth login`。支持直接传入任意 B 站链接、BV / AV 号、`b23.tv` 短链或手机端分享文本：

```bash
bili-dl web                                       # 启动本地网页界面（默认打开浏览器，搜词或贴链接即用）
bili-dl                                           # 打开全屏终端交互界面（TUI）
bili-dl search "生成式软件工程"                     # 全站搜索视频（加 --type user 搜 UP，--in 搜合集/收藏夹/空间）
bili-dl BV1ra411d7xU                              # 下载视频 + 独立音频（自动写入标题、UP 主、简介与封面图）
bili-dl -a BV1ra411d7xU                           # 仅提取音频（保留原流，不做二次转码）
bili-dl -s --all-subs BV1ra411d7xU                # 导出全部可用字幕（通用 SRT 格式）
bili-dl digest BV1ra411d7xU --stdout              # 一条命令输出视频文稿（简介 + 时间轴字幕 + 精选热评），可直读或喂给 AI
bili-dl comments BV1ra411d7xU --with-replies      # 导出主评论与完整楼中楼回复树 JSON
```

## 给人用，也给 AI 用

`bili-dl` 把同一套核心能力同时提供给**日常使用者**、**AI Agent / 自动化脚本**和 **Python 开发者**：

### 给人用：直观、省心、开箱整齐
- **本地网页端（`bili-dl web`）**：单一输入框同时支持贴链接与按回车搜索视频/UP 主；粘贴单视频自动识别高清封面、分 P 与字幕状态，按「**视 · 音 · 文**」一键获取视频、音频、视频文稿、字幕或评论；点选 UP 主可浏览其合集/系列并带 `# @dir:` 送入批量队列自动分文件夹归档；内置 FIFO 任务队列与可展开队列抽屉（检索、预览与下载排队互不阻塞），支持视频 / 音频 / 文稿三目录独立配置、大号二维码扫码与自动亮/暗外观。
- **全屏终端界面（`bili-dl`）**：打开即聚焦输入框，支持粘贴链接识别或直接回车搜索视频/UP 主与合集；三行横向「视 · 音 · 文」动作区配单键直达（`v` 视频、`a` 音频、`d` 视频文稿），通过 `Ctrl+B / Ctrl+A / Ctrl+S` 按需呼出批量清单、全屏扫码与三目录偏好设置，内置暗色 / 灰调 / 亮色 / 透明 4 套主题。
- **三桶整洁落盘与合集自动归档**：视频/字幕/封面默认归入 `Videos/bili_videos`，独立音频归入 `Music/bili_audio`，视频文稿/评论/清单归入 `Documents/bili_docs`（三目录各自可独立自定义）；合集/系列/收藏夹/UP 空间导出的清单自动带 `# @dir:` 指令，批量执行时在三桶下对称创建合集子目录（可用 `--flat` 关闭）；MP4 与 M4A 默认自动写入标题、UP 主、简介与高清封面图。
- **安全省心、防误操作**：扫码后自动按需续期，不需要导出浏览器 Cookie；登录会话按系统级安全策略本机加密/隔离保存，退出登录同步吊销远端会话；默认跳过已存在文件，避免意外覆盖。

### 给 AI 与自动化用：脚本化 CLI、结构干净
- **专为脚本与 AI Agent 设计的 CLI**：全部功能均可通过清晰的命令行子命令无交互调用，支持 `--stdout` / `--manifest` 管道直出、`--json` 结构化输出（只读/无状态查询输出单个 JSON 对象，落盘/登录任务输出 NDJSON 事件流）、无阻塞两段式云端登录（`auth qr-init --qr-image qr.png` → `auth qr-complete <key>`）与明确退出码（`0` 成功 / `1` 失败 / `2` 参数错误 / `3` 未登录 / `130` 取消），天然适配 Shell 脚本、定时任务与各类 AI Coding Agent。
- **端到端统一检索（`search`）**：一个命令覆盖全站视频/UP 主搜索、UP 合集总览、合集/系列/收藏夹/稍后再看与空间投稿筛选（`--in`、`--type`、`--sort`、`--save`、`--manifest`、`--json`），支持 `space.bilibili.com/<uid>/lists?sid=<id>` 等全形态链接，让 AI Agent 先精准找源再按需抓取。
- **一条命令拿到完整视频文稿（`digest`）**：把视频简介、带 `[00:00]` 时间戳的字幕与精选热评/楼中楼去噪后合并为单份极简结构化 `.md` 文稿（比缩进 JSON 省一半 Token，人眼直读与喂给 AI 俱佳；脚本需要时可加 `--format json`），按档位控制评论深度，避免全量拉取撑爆上下文或触发风控。
- **开箱可用的 Agent Skill 与 Python SDK**：仓库内置标准 [Agent Skill (`skills/bili-dl/SKILL.md`)](https://github.com/Echoziness/bili-dl/blob/main/skills/bili-dl/SKILL.md)，可直接交给 Claude Code、Cursor、Codex 等 AI Agent 使用；Python 开发者也能通过 `BiliClient` 直接在代码或工作流中集成全部能力。

## 统一检索与合集归档

在本地网页端或 TUI 输入关键词按回车，即可直接检索全站视频与 UP 主、点进 UP 主浏览合集/系列，或把整个合集/收藏夹带上 `# @dir:` 送入批量队列自动按文件夹归档：

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-search-dark.png?v=1">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-search-light.png?v=1">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/web-search-light.png?v=1" alt="bili-dl 统一检索界面：支持全站视频与 UP 主搜索、排序切换及合集清单提取" width="100%">
</picture>

CLI 与 AI Agent 同样可通过同一套 `search` 命令完成「找源 → 存清单 → 批量归档」端到端闭环：

```bash
bili-dl search "生成式软件工程"                                                 # 全站搜索视频（--sort views/newest/favorites）
bili-dl search "蒋炎岩" --type user                                             # 搜索 UP 主并获取 UID
bili-dl search --in 202224425 --type collection                                 # 查看指定 UP 主的全部合集与系列
bili-dl search "https://space.bilibili.com/202224425/lists?sid=8942017" --save  # 导出带 # @dir: 的清单到默认 bili_docs，供 --batch 自动建子目录
```

## 为 AI 与阅读准备的视频文稿模式

想快速阅读一个 B 站视频的完整文字信息，或直接交给 Claude、ChatGPT、NotebookLM 与 AI Agent 分析，用 `digest`：

```bash
# 直接输出到标准输出，方便管道传给 AI 工具或脚本
bili-dl digest BV1ra411d7xU --stdout

# 保存为单个极简结构化 .md 文件（如需 JSON 可加 --format json）
bili-dl digest BV1ra411d7xU

# 按需要控制评论区采样深度（默认 standard）
bili-dl digest BV1ra411d7xU --comment-depth none      # 只要视频信息 + 字幕，不拉评论
bili-dl digest BV1ra411d7xU --comment-depth brief     # 前 20 条热评，不展开楼中楼
bili-dl digest BV1ra411d7xU --comment-depth standard  # 前 20 条热评 + 前 5 条热门评论各 5 条楼中楼（默认）
bili-dl digest BV1ra411d7xU --comment-depth deep      # 前 50 条热评 + 前 15 条热门评论各 10 条楼中楼
```

输出的单份文稿包含三个清晰区块（支持直接在 VS Code、Obsidian、NotebookLM 或 AI 对话框打开）：
- **视频信息**：标题、UP 主、分区、发布时间、时长、简介、播放/点赞/投币/收藏/评论统计、分 P 列表。
- **字幕正文**：`[00:00]` 时间戳逐行排列（无官方字幕时诚实标注 `unavailable`，不会报错中断）。
- **精选评论**：去噪后的高赞主评论与热门楼中楼，标注 `[置顶]`、`[UP]`、`[UP赞]` 与截断状态。

## 全屏终端界面（TUI）

习惯纯键盘操作或在 SSH / 终端里工作时，直接运行 `bili-dl` 即可进入无框全屏交互界面，与网页端共用同一套「视 · 音 · 文」单列直达流程：

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-dark.png?v=3">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-light.png?v=3">
  <img src="https://raw.githubusercontent.com/Echoziness/bili-dl/main/docs/assets/tui-dark.png?v=3" alt="bili-dl 全屏终端交互界面：单列聚焦舞台与视/音/文稿单键直达" width="100%">
</picture>

<details>
<summary><strong>查看终端界面快捷键</strong></summary>

<br>

| 快捷键 | 功能 |
| --- | --- |
| `Enter` / `/` | 识别视频、打开合集/空间，或回车搜索全站视频与 UP 主 / 随时聚焦回顶部输入框 |
| `Ctrl+U` | 在输入框内一键清空已粘贴内容 |
| `v` `m` `c` / `a` / `d` `s` `r` | 识别后单键直达：视频、视+音、封面 / 音频 / 视频文稿、字幕、评论 |
| `Ctrl+B` / `Ctrl+A` / `Ctrl+S` | 按需打开「批量与清单」/「账号与扫码」/「偏好与设置」浮层 |
| `Ctrl+T` | 循环切换 4 套主题（暗色 / 灰调 / 亮色 / 透明） |
| `Ctrl+L` | 展开 / 收起活动日志抽屉 |
| `Esc` | 取消任务、退出输入焦点、返回首屏或关闭弹窗 |
| `F1` / `?` | 查看快捷键与帮助 |
| `Ctrl+Q` | 退出应用 |

</details>

## Python SDK

在 Python 脚本、数据流程或自定义 AI Agent 工具中直接调用：

```python
from pathlib import Path
from bili_dl import (
    BiliClient,
    CommentDepth,
    CommentRequest,
    Credential,
    DigestRequest,
    MediaMode,
    MediaRequest,
)

# 复用本地已登录会话
with BiliClient.from_default_config() as client:
    # 1. 下载视频 + 独立音频（自动内嵌元信息与封面）
    res = client.download_media("BV1ra411d7xU", MediaRequest(mode=MediaMode.ALL))
    print(res.status, res.artifacts)

    # 2. 直接在内存构建结构化视频文稿对象（VideoDigest），供 AI / Agent 消费
    digest = client.build_digest(
        "BV1ra411d7xU",
        DigestRequest(comment_depth=CommentDepth.STANDARD),
    )
    print(digest.payload["video"]["title"], digest.payload["comments"]["fetched"])

# 也可直接传入内存凭证（不读写本地会话文件）
cred = Credential(sessdata="...", bili_jct="...")
with BiliClient(credential=cred, proxy="socks5://127.0.0.1:1080") as client:
    cmt = client.download_comments(
        "BV1ra411d7xU",
        CommentRequest(limit=100, with_replies=True, output_dir=Path("./out")),
    )
```

## 常用命令

| 场景 | 命令 |
| --- | --- |
| 启动本地网页界面 / 全屏终端界面 | `bili-dl web` / `bili-dl`（或 `bili-dl tui`） |
| 快捷下载（视频 + 独立音频） | `bili-dl URL`（等同 `bili-dl download URL`） |
| 仅视频 / 仅音频 / 仅字幕 | `bili-dl -v URL` / `bili-dl -a URL` / `bili-dl -s URL` |
| 多 P 与画质 / 编码偏好 | `bili-dl download URL -p 1-3 --quality 1080p --vcodec hevc` |
| 指定语言或全部字幕轨 | `bili-dl -s URL --sub-lang zh-CN --sub-lang en-US` / `--all-subs` |
| 统一检索（全站视频/UP、合集总览、范围清单） | `bili-dl search "关键词"` / `--type user` / `--in UID --type collection` / `SCOPE_URL --save`（或 `--manifest`） |
| 导出视频文稿 / 管道直出 | `bili-dl digest URL` / `bili-dl digest URL --stdout` |
| 查看视频元信息 / 下载高清封面 | `bili-dl info URL` / `bili-dl cover URL` |
| 导出评论 / 回复树 / 指定楼中楼（默认上限 200，`--limit 0` 不限） | `bili-dl comments URL` / `--with-replies` / `--root ROOT_ID` |
| 批量下载 / 批量导文稿 / 批量导评论（自动按 `# @dir:` 分文件夹，加 `--flat` 关闭） | `bili-dl download --batch urls.txt` / `digest --batch` / `comments --batch` |
| 扫码登录 / 无阻塞两段式登录 / 状态 / 退出 | `bili-dl auth login` / `auth qr-init --qr-image qr.png` → `auth qr-complete KEY` / `auth status` / `auth logout` |
| 初始化 / 查看配置 | `bili-dl config init` / `bili-dl config show` / `bili-dl config path` |
| 脚本与 Agent 结构化 JSON 输出 | `bili-dl --json search "关键词"` / `bili-dl --json download URL` |

全局选项（`--config`、`--session-dir`、`--proxy`、`--no-color`、`-q/--quiet`、`--json`）放在子命令前后均可。

## 文档与许可

- [详细使用说明](https://github.com/Echoziness/bili-dl/blob/main/docs/usage.md) · [安全策略](https://github.com/Echoziness/bili-dl/blob/main/SECURITY.md) · [更新记录](https://github.com/Echoziness/bili-dl/blob/main/CHANGELOG.md) · [问题反馈](https://github.com/Echoziness/bili-dl/issues)
- [开发说明](https://github.com/Echoziness/bili-dl/blob/main/docs/development.md) · [排障记录](https://github.com/Echoziness/bili-dl/blob/main/docs/troubleshooting.md) · [第三方组件说明](https://github.com/Echoziness/bili-dl/blob/main/docs/third-party.md)

本项目基于 [MIT License](https://github.com/Echoziness/bili-dl/blob/main/LICENSE) 开源。仅面向普通用户投稿（BV/AV）的个人学习研究、离线归档与文本摘要整理；请尊重创作者著作权与平台服务条款，勿用于商业用途、未经授权的二次分发或受版权保护的番剧/付费内容。
