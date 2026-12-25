# 详细使用说明

[返回项目首页](../README.md)

[安装与升级](#安装与升级) · [登录与会话](#登录与会话) · [下载与命名](#下载与命名) · [字幕与评论](#字幕与评论) · [交互菜单](#交互菜单) · [配置与目录](#配置与目录) · [Python SDK](#python-sdk) · [常见问题](#常见问题)

## 安装与升级

需要 Python 3.11+，推荐使用 pipx：

```bash
pipx install bili-dl
pipx upgrade bili-dl
```

`yt-dlp` 与平台内置 FFmpeg（经 `imageio-ffmpeg`）随依赖自动安装；Windows 原生 ARM64、Alpine/musl 等未提供内置二进制的平台可安装系统 FFmpeg 或通过 `IMAGEIO_FFMPEG_EXE` 指定可执行文件路径。

## 登录与会话

```bash
bili-dl auth login              # 终端扫码登录（空间不足时自动仅展示确认网址）
bili-dl auth login --url-only   # 仅输出确认网址
bili-dl auth status             # 只读查看账号与续期状态
bili-dl auth logout             # 清除本地 session.json
```

扫码登录建立独立的 B 站 Web 会话，不读取浏览器配置或 Cookie。会话凭据与自动续期状态统一保存在受限权限（POSIX `0600`）的单一 `session.json` 文件中，由跨进程锁保护。下载前按 UTC 日至多检查一次服务端是否要求续期，仅在需要时自动刷新并确认旧凭证。

## 下载与命名

```bash
bili-dl BV1Got26ZE5K                                # 快捷下载（视频 + 独立音频）
bili-dl -v BV1Got26ZE5K                             # 仅视频（保留声音）
bili-dl -a BV1Got26ZE5K                             # 仅音频（无损 faststart 容器）
bili-dl download BV1Got26ZE5K -p 1-3 --quality 1080p
bili-dl download BV1Got26ZE5K --vcodec hevc --acodec flac
bili-dl download --batch urls.txt --overwrite
```

- **统一安全命名**：默认单 P 为 `标题 [BVxxx].ext`，多 P 自动带 `pN`（如 `标题 [BVxxx] p2.mp4`），避免同标题或多分 P 互相覆盖；可用 `--template "{title} [{bvid}]/{title}"` 自定义相对路径模板。
- **冲突保护与原子发布**：所有下载与后处理均在同卷隐藏临时目录中完成，校验通过后原子移动至目标目录；默认冲突策略为 `skip`（跳过已有非空文件），可通过 `--overwrite` 或 `--conflict rename` 调整。
- **机器输出与退出码**：任意命令附加 `--json` 向 stdout 输出结构化 NDJSON 事件流与最终结果对象。退出码：`0` 成功/跳过、`1` 失败或部分完成、`2` 参数/配置错误、`3` 未登录或会话失效、`130` 用户取消。

## 字幕与评论

```bash
# 字幕（自动 WBI 签名，UTF-8 BOM + CRLF SRT）
bili-dl -s BV1Got26ZE5K
bili-dl -s BV1Got26ZE5K --sub-lang zh-CN --sub-lang en-US
bili-dl -s BV1Got26ZE5K --all-subs -p all

# 主评论、楼中楼与批量导出（原子流式 UTF-8 JSON, schema_version: 2）
bili-dl comments BV1Got26ZE5K
bili-dl comments BV1Got26ZE5K --sort hot --limit 100
bili-dl comments BV1Got26ZE5K --root 317745878352 --limit 50
bili-dl comments --batch urls.txt --full
```

- 字幕 CDN 与 `b23.tv` 短链解析绝不携带登录 Cookie；默认取首条可用轨道，支持按语言优先级匹配或 `--all-subs`。
- 评论默认导出阅读友好的精简字段（`--full` 保留原始字段，两种模式均去掉嵌套回复预览）；仅在接口明确结束或楼中楼返回空页时 `result.complete` 才为 `true`。失败或 Ctrl+C 保留已有旧文件。

## 交互菜单

直接运行 `bili-dl`（或 `bili-dl tui`）打开轻量引导菜单，覆盖下载、评论/楼中楼、批量任务（支持仅重试失败项）、扫码登录与账号状态、会话设置及安全配置导出。下载与评论过程中实时展示 Rich 进度条，按 Ctrl+C 立即取消并返回首页；在 `TERM=dumb` 或非增强终端下自动降级为数字菜单。

## 配置与目录

跨平台目录通过 `platformdirs` 自动适配（尊重 Windows 迁盘的库目录与 Linux XDG `user-dirs.dirs`）。运行 `bili-dl config path` 查看本机路径，`bili-dl config init` 生成默认 `config.toml`（默认不覆盖已有文件）：

```toml
version = 1

[paths]
output_dir = "~/Videos/bilibili_videos"
audio_dir = "~/Music/bilibili_audio"
# session_dir = "~/.config/bili-dl"

[network]
proxy = ""          # 空串显式直连；省略时读取环境代理；支持 http/https/socks4/socks5
insecure = false    # 仅影响 yt-dlp；认证与内容 API 始终校验 TLS
timeout = 15

[download]
mode = "all"        # all | video | audio | subtitle
conflict = "skip"   # skip | overwrite | rename
quality = "best"    # best | 4k | 1080p | 720p
vcodec = "any"      # any | avc | hevc | av1
acodec = "any"      # any | flac | aac

[subtitles]
languages = []

[comments]
sort = "newest"     # newest | hot
fields = "lean"     # lean | full
```

配置文件、命令行与交互输入中的路径均统一展开 `~` 与环境变量。代理优先级为 `命令行 --proxy > config.toml > HTTPS_PROXY / https_proxy / HTTP_PROXY / http_proxy > 直连`。

## Python SDK

```python
from bili_dl import BiliClient, CancelToken, Credential, MediaMode, MediaRequest

cancel = CancelToken()
with BiliClient(credential=Credential(sessdata="...", bili_jct="...")) as client:
    result = client.download_media(
        "BV1Got26ZE5K",
        MediaRequest(mode=MediaMode.ALL),
        on_event=lambda ev: print(ev.to_dict()),
        cancel=cancel,
    )
```

`BiliClient` 零 UI 依赖、无全局状态，可在异步 TUI/GUI 的工作线程中安全运行并通过 `CancelToken` 与 `EventSink` 与界面层通信。

## 常见问题

### Windows 受控文件夹访问（CFA）拦截 FFmpeg

开启 Windows Defender「受控文件夹访问」时，未获放行的 FFmpeg 可能无法写入视频或音乐库，表现为 `No such file or directory` 或 `Bad file descriptor`。请在 **Windows 安全中心 → 勒索软件防护 → 受控文件夹访问 → 允许应用** 中放行 `imageio-ffmpeg` 安装目录内的 FFmpeg 程序（或外部指定的 FFmpeg）。

### Hi-Res / 杜比与音频编码

音频提取与整理全程 `-c:a copy` 无损重封装为标准 MP4 容器（保留原 FLAC / E-AC-3 / AAC 编码、采样率与位深），不转码降级；播放高规格音频需要播放器支持对应编码。
