# 详细使用说明

[返回项目首页](../README.md)

[安装与升级](#安装与升级) · [登录与会话](#登录与会话) · [下载与命名](#下载与命名) · [字幕与评论](#字幕与评论) · [本地网页界面](#本地网页界面) · [全屏交互界面](#全屏交互界面) · [配置与目录](#配置与目录) · [Python SDK](#python-sdk) · [升级指南](#从-1x-升级到-20) · [常见问题](#常见问题)

## 安装与升级

需要 Python 3.11+，推荐使用 `uv tool` 或 `pipx`：

```bash
uv tool install bili-dl             # 或 pipx install bili-dl
uv tool install "bili-dl[desktop]"  # 可选：增加本地独立桌面窗口模式（Windows WebView2）
uv tool upgrade bili-dl             # 或 pipx upgrade bili-dl
```

Windows 非技术用户也可直接前往 GitHub Releases 下载免安装便携包 `bili-dl-v*-windows-x64.zip`，右键「全部解压缩」后双击 `bili-dl.exe` 即可运行（内置纯 LGPL FFmpeg，无需安装 Python）。

`yt-dlp` 与平台内置 FFmpeg（经 `imageio-ffmpeg`）随依赖自动安装；Windows 原生 ARM64、Alpine/musl、Android Termux 等未提供内置二进制的平台会自动回退查找系统 `PATH` 中的 `ffmpeg`，也可通过 `IMAGEIO_FFMPEG_EXE` 指定可执行文件路径。

- **Android Termux 示例**：先安装系统 Python 与 FFmpeg，再安装 `bili-dl`：
  ```bash
  pkg update && pkg install python ffmpeg
  pip install bili-dl
  ```
- **AI Agent Skill**：仓库内置 [skills/bili-dl/SKILL.md](../skills/bili-dl/SKILL.md)，可直接复制到或通过技能管理工具安装到 Claude Code、Cursor、Codex 等 AI Agent 的 skills 目录。

## 登录与会话

```bash
bili-dl auth login                         # 交互终端扫码登录（空间不足时自动仅展示确认网址）
bili-dl auth login --url-only              # 交互终端仅输出确认网址
bili-dl auth qr-init --qr-image ./qr.png   # 两段式①：生成二维码 PNG + 确认网址 + qrcode_key 后立即退出（云端 AI / 无交互）
bili-dl auth qr-complete <qrcode_key>      # 两段式②：手机确认后换取会话落盘（默认 --wait 15，--wait 0 瞬检）
bili-dl auth status                        # 只读查看账号与续期状态
bili-dl auth logout                        # 吊销远端会话并清除本地 session.json
```

扫码登录建立独立的 B 站 Web 会话，不读取浏览器配置或 Cookie。会话与续期状态统一保存在独立于 `config.toml` 的本机状态目录（Windows `%LOCALAPPDATA%\bili-dl`、Linux `$XDG_STATE_HOME/bili-dl`、macOS `~/Library/Application Support/bili-dl`）下的单一 `session.json` 文件中，由同目录 `.session.lock` 跨进程锁保护：

- **落盘保护**：Windows 使用系统原生当前用户 DPAPI（`CryptProtectData`，零弹窗、不落明文凭证，拷至其他用户或机器无法解密）；POSIX 强制目录 `0700`、会话与锁文件 `0600`。
- **目录隔离与防泄露**：默认与配置目录分离，避免 Windows 域漫游同步或误随 `~/.config` dotfiles 推送到 Git 仓库；退出登录（`auth logout`）会先尽力调用 B 站服务端注销接口吊销当前会话，再删除本地文件（断网不阻塞本地清除）。
- **传输与威胁边界**：全链路（B 站 API、CDN 媒体流、短链与 `yt-dlp` 兼容层）始终强制校验系统 TLS 证书；CDN/封面/字幕/短链请求绝不携带 Cookie。注：OS 用户级加密与权限模型防止跨用户、误同步与离线拷贝泄露，但同系统当前登录用户下的恶意进程原则上仍与用户同权，请勿在不受信任设备上保持登录。

任务启动前按 UTC 日至多检查一次服务端是否要求续期，仅在需要时自动刷新、在线强校验并确认旧凭证。

## 下载与命名

```bash
bili-dl BV1ra411d7xU                                # 快捷下载（视频 + 独立音频）
bili-dl -v BV1ra411d7xU                             # 仅视频（保留声音）
bili-dl -a BV1ra411d7xU                             # 仅音频（原流直出不二次转码）
bili-dl download BV1ra411d7xU -p 1-3 --quality 1080p
bili-dl download BV1ra411d7xU --vcodec hevc --acodec flac
bili-dl download BV1ra411d7xU --no-metadata         # 不写入容器元数据与封面图
bili-dl info BV1ra411d7xU                           # 只读解析视频完整元数据与分 P
bili-dl cover BV1ra411d7xU                          # 独立下载高清封面原图
bili-dl digest BV1ra411d7xU                         # 导出单文件视频文稿 .md（简介 + 时间轴字幕 + 精选热评，默认落盘 Documents/bili_docs）
bili-dl digest BV1ra411d7xU --stdout                # 直接将视频文稿输出到 stdout（便于管道传给 AI / Agent）
bili-dl search "生成式软件工程" --sort views         # 全站搜索视频（--type user 搜 UP 主）
bili-dl search --in 202224425 --type collection     # 查看指定 UP 主的全部合集与系列
bili-dl search "https://space.bilibili.com/202224425/lists?sid=8942017" --save      # 直接导出带 # @dir: 的批量清单到默认 bili_docs
bili-dl search "https://space.bilibili.com/202224425/lists?sid=8942017" --manifest  # 输出带 # @dir: 的批量清单到 stdout
bili-dl search "第3讲" --in ml123456 -o list.txt     # 在收藏夹/合集/空间内按关键词筛选并导出到指定路径
bili-dl download --batch list.txt --overwrite       # 批量下载（自动按 # @dir: 建立合集子目录，加 --flat 忽略）
```

- **线路选择与断点续传**：普通投稿（BV/AV）音视频默认按官方返回的候选播放流地址顺序优先尝试稳定节点，单流异常自动故障转移并支持 HTTP `Range` 断点续传；显式 `--format` 自定义选择或非标准流自动回退兼容层处理（本项目仅支持普通投稿视频，不支持番剧/影视与付费课程）。
- **原生容器元数据与封面内嵌**：下载 MP4 视频与 M4A 音频时默认通过 FFmpeg `-f ffmetadata` + `-c copy` 写入标题、UP 主、发布日期、分区、简介与规范链接，同时将高清封面原图以 `attached_pic` 嵌入容器（JPEG/PNG 零重编码直通，WebP 自动转单帧 JPEG；封面拉取异常自动软降级跳过，不影响主下载；可用 `--no-metadata` 统一关闭）。

- **统一安全命名**：默认单 P 为 `{title} [{bvid}].ext`，多 P 自动带 `p{part}`（如 `标题 [BVxxx] p2.mp4`），避免同标题或多分 P 互相覆盖。
- **自定义相对模板**：支持 `--template` 或在 `config.toml` 中配置 `download.filename_template`，可用占位符包括 `{title}`、`{bvid}`、`{aid}`、`{part}`、`{part_title}`、`{owner}`、`{lan}`、`{root_id}`、`{sort}`，支持整数补零（如 `{part:02d}`）与正斜杠子目录（如 `{title} [{bvid}]/{title}`），自动清洗非法字符、转义 Windows 保留名并拒绝越界路径。
- **冲突保护与原子发布**：所有下载与后处理均在同卷隐藏临时目录中完成，校验通过后原子移动至目标目录；默认冲突策略为 `skip`（跳过已有非空文件），在 `all` 模式下若本地视频已存在但缺独立音频，会直接复用本地视频单遍提取音频而免重下。可通过 `--overwrite` 或 `--conflict rename` 调整策略。
- **机器输出与退出码**：附加 `--json` 时，只读/无状态查询命令（`info`、`search` 查询模式、`config path/show`、`auth qr-init`）向 stdout 输出单个完整 JSON 对象，落盘与登录任务命令（`download`、`digest`、`comments`、`cover`、`search --save/-o`、`auth qr-complete`、`auth login`）向 stdout 输出结构化 NDJSON 事件流与最终结果对象（人类提示统一发到 stderr）。退出码：`0` 成功/跳过、`1` 失败或部分完成（`PARTIAL`）、`2` 参数/配置错误、`3` 未登录或会话失效、`130` 用户取消。

## 字幕与评论

```bash
# 字幕（自动 WBI 签名，UTF-8 BOM + CRLF SRT）
bili-dl -s BV1ra411d7xU
bili-dl -s BV1ra411d7xU --sub-lang zh-CN --sub-lang en-US
bili-dl -s BV1ra411d7xU --all-subs -p all

# 主评论、完整回复树、楼中楼与批量导出（原子流式 UTF-8 JSON, schema_version: 2）
bili-dl comments BV1ra411d7xU
bili-dl comments BV1ra411d7xU --sort hot --limit 100
bili-dl comments BV1ra411d7xU --with-replies --reply-limit 20
bili-dl comments BV1ra411d7xU --root 317745878352 --limit 50
bili-dl comments --batch urls.txt --full
# 面向人与 AI 阅读的单文件视频文稿（默认极简结构化 .md，可选 --format json）
bili-dl digest BV1ra411d7xU                                  # 默认 standard：20 条热评 + 前 5 条各 5 条楼中楼
bili-dl digest BV1ra411d7xU --comment-depth none             # 只要视频信息与字幕，不拉评论
bili-dl digest BV1ra411d7xU --comment-depth brief            # 前 20 条热评，不展开楼中楼
bili-dl digest BV1ra411d7xU --comment-depth deep             # 前 50 条热评 + 前 15 条各 10 条楼中楼
bili-dl digest BV1ra411d7xU --format json                    # 导出标准缩进 JSON（.digest.json）
bili-dl digest BV1ra411d7xU --stdout                         # 直接输出到标准输出，适合管道接入 AI / Agent
bili-dl digest --batch urls.txt
```

- `digest` 默认输出单后缀 `{title} [{bvid}].md` 极简结构化视频文稿（零冗余装饰、比缩进 JSON 省约一半 Token、在编辑器和 AI 平台中均易读），汇总视频元信息、`[00:00]` 字幕正文（无官方字幕时诚实标注 `unavailable`）与高信噪比有界评论（标注 `[置顶]` / `[UP]` / `[UP赞]` 与截断状态）；需要机器解析字段时可加 `--format json` 或调用 Python SDK `build_digest()`。不做无上限全量拉取，需要全量评论请使用 `comments` 子命令。
- 字幕接口 `/x/player/wbi/v2` 自动使用 WBI 签名；字幕 CDN、封面原图与 `b23.tv` 短链解析绝不携带登录 Cookie。默认取首条可用轨道，支持按语言优先级匹配或 `--all-subs`。
- 评论默认导出阅读友好的精简字段（`--full` 保留原始字段，两种模式均去掉嵌套回复预览），主评论默认上限 `--limit 200`（显式 `--limit 0` 表示不限，避免热门视频深度翻页触发风控）；开启 `--with-replies` 时跳过 `rcount == 0` 的主评并按 `--reply-limit`（默认 20，`0` 不限）受控节流拉取楼中楼，结果写入 `.comments.tree.json`（`kind: "comment_tree"`）。失败或 Ctrl+C 保留已有旧文件。

## 本地网页界面

运行 `bili-dl web` 启动本地轻量图形界面并自动打开默认浏览器：

```bash
bili-dl web                                                # 默认仅监听本机 127.0.0.1 随机空闲端口
bili-dl web --app                                          # 以独立桌面窗口运行（需安装 [desktop] 可选依赖）
bili-dl web --port 8765 --no-open                          # 指定端口且不自动弹出浏览器
bili-dl web --host 0.0.0.0 --password "your-pass"          # 局域网手机访问（必须设置访问口令）
```

- **贴链接即识别，按回车即搜索**：首屏聚焦单一输入框，粘贴单视频自动展现高清封面、分 P 芯片与字幕状态，按「视 · 音 · 文」一键获取视频、音频、视频文稿、字幕或评论；输入关键词按回车展开带封面的 `[视频 | UP 主]` 候选卡（严禁边打字边联网），点选 UP 主可浏览其合集/系列并在空间内筛投稿，点选合集自动带 `# @dir:` 送入「批量与清单」抽屉审阅后执行。
- **视频文稿即读即复制，任务队列互不阻塞**：视频文稿（简介 + 时间轴字幕 + 精选热评）直接在当前页展开，支持实时切换评论采样深度与格式（Markdown / JSON），一键复制给 AI 或复用内存结果直接保存到 `bili_docs`；下载任务由统一 FIFO 队列管理，检索、预览与下载排队互不阻塞。
- **大号矢量扫码、三目录独立配置与渐进浮层**：右上角分别收纳「批量与清单」、大号 SVG 二维码登录与 `⚙` 偏好面板（本机模式下可分别独立自定义视频目录 / 音频目录 / 文稿目录并持久化到 `config.toml`；桌面壳模式三个目录均提供原生「浏览…」与「打开」按钮）。
- **严格安全边界**：本机模式使用进程级随机启动令牌换取 `HttpOnly; SameSite=Strict` 会话并立即从地址栏清除令牌，且强制校验 Host（防 DNS Rebinding）与同源 CSRF；局域网模式强制要求 `--password` 或环境变量 `BILI_DL_WEB_PASSWORD`，自动锁定默认输出目录防路径穿越，并禁用远程关服（局域网默认明文 HTTP，仅建议在可信内网使用；**严禁使用 `ngrok` / `frp` / 反向代理将默认 `127.0.0.1` 模式直接暴露到公网**）。

## 全屏交互界面

直接运行 `bili-dl`（或 `bili-dl tui`）打开基于 Textual 的全屏无框交互界面：

- **单列聚焦舞台 + 极轻顶栏**：采用居中单列舞台与 1 行极轻顶栏（`80×24` 终端一屏完整呈现，零侧栏占宽），打开即聚焦输入框且零启动网络探测；粘贴单视频链接按 `Enter` 自动展开元信息、字幕状态与三行横向「视 · 音 · 文」动作区；输入普通关键词按 `Enter` 在主舞台展开键盘候选列表（`↑/↓` + `Enter` 选视频或查看 UP 主合集）；粘贴具体合集/收藏夹链接自动进入「批量与清单」浮层。
- **纯键盘流畅操作**：识别完成后自动聚焦动作区，支持单键直达（`v` 下载视频、`m` 视+音、`c` 封面、`a` 音频、`d` 视频文稿、`s` 字幕、`r` 评论）、`/` 随时回输入框、`Ctrl+U` 一键清空输入、`Esc` 取消/退出输入/返回首屏；无在线字幕时自动禁用字幕按钮，分 P / 文稿深度 / 评论上限（默认 200，`0` 不限）按需折叠展开。
- **三枚渐进披露浮层**：`Ctrl+B` 打开「批量与清单」（支持范围链接 + 可选关键词筛选提取带 `# @dir:` 的清单 + 复用内存保存 `.txt` + 全 7 项能力批量与「仅重试失败项」），`Ctrl+A` 打开「账号与扫码」（只读状态与全屏铺开的高清半块二维码），`Ctrl+S` 打开「偏好与设置」（画质/编码/视频·音频·文稿三目录独立编辑/代理/元数据开关/主题与安全导出 `config.toml`）。
- **底部任务队列与主题兼容**：任务运行时底部轻盈浮起进度条（速率 + ETA + 排队计数 + 取消），下载进行中可继续追加后续任务排队执行，`Ctrl+L` 按需拉开日志抽屉，空闲零噪点；内置 **暗色 / 灰调 / 亮色 / 透明背景** 四套配色方案（`Ctrl+T` 切换，`F1` / `?` 帮助）；遵循 `--no-color` / `NO_COLOR`，`TERM=dumb` 下给出明确 CLI 提示。

## 配置与目录

跨平台目录通过 `platformdirs` 自动适配（尊重 Windows 迁盘的库目录与 Linux XDG `user-dirs.dirs`）。运行 `bili-dl config path` 查看本机路径，`bili-dl config init` 生成默认 `config.toml`（默认不覆盖已有文件，并剥离含认证信息的代理 URL）：

```toml
version = 1

[paths]
output_dir = "~/Videos/bili_videos"    # 视频 / 字幕 / 封面（Linux 默认 ~/Downloads/bili_videos）
audio_dir = "~/Music/bili_audio"       # 独立音频 M4A（Linux 默认 ~/Downloads/bili_audio）
doc_dir = "~/Documents/bili_docs"      # 视频文稿 / 评论 JSON / 批量清单 .txt
# session_dir = "~/.local/state/bili-dl"

[network]
proxy = ""          # 空串显式直连；省略时读取环境代理；支持 http/https/socks5/socks5h
timeout = 15

[download]
mode = "all"        # all | video | audio | subtitle
conflict = "skip"   # skip | overwrite | rename
quality = "best"    # best | 4k | 1080p | 720p
vcodec = "any"      # any | avc | hevc | av1
acodec = "any"      # any | flac | aac
# filename_template = "{title} [{bvid}]"

[subtitles]
languages = []      # 空列表默认首条；可填 ["zh-CN", "ai-zh"]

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
        "BV1ra411d7xU",
        MediaRequest(mode=MediaMode.ALL),
        on_event=lambda ev: print(ev.to_dict()),
        cancel=cancel,
    )
```

`BiliClient` 零 UI 依赖、无全局状态，支持 `FileSessionStore`、`MemorySessionStore` 或自定义 `SessionStore`，可在异步 TUI / GUI / 服务的工作线程中安全运行并通过 `CancelToken` 与 `EventSink` 与调用方通信。

## 从 1.x 升级到 2.0

`2.0.0` 将列表提取统一为检索体系并完成三桶落盘架构，以下变更需升级用户留意：

| 变更项 | 1.x | 2.0.0 |
| --- | --- | --- |
| 列表与检索命令 | `bili-dl list SCOPE_URL` | 统一 `bili-dl search`（支持全站视频/UP、UP 合集总览、范围筛选、`--save` / `--manifest`） |
| 默认三桶目录 | `bilibili_videos` / `bilibili_audio` | `bili_videos` / `bili_audio` / `bili_docs`（视频文稿、评论 JSON、批量清单 `.txt` 独立归档；`config.toml` 新增 `[paths] doc_dir`） |
| 合集批量归档 | 平铺输出到根目录 | 范围清单自动附带 `# @dir: <标题>`，批量执行自动在三桶建同名子目录（加 `--flat` 忽略） |
| Python SDK | `fetch_list()` / `save_list()` / `export_list()` / `VideoList` | `search()` / `save_search()` / `export_search()` / `SearchResult` |

## 从 0.5.x 升级到 1.0

`1.0.0` 是一次面向 SDK 与长期维护的架构断代，以下变更需升级用户留意：

| 变更项 | 0.5.x | 1.0.0 |
| --- | --- | --- |
| 账号命令 | `bili-dl auth -i` / `-c` / `--logout` | `bili-dl auth login` / `status` / `logout` |
| 评论命令 | `bili-dl -c URL` 或 `comments` 子命令 | 统一 `bili-dl comments URL`（含 `--root` 与 `--batch`） |
| 配置命令 | 交互菜单导出或 `--config` | `bili-dl config init` / `show` / `path` |
| 会话存储 | `cookies_bilibili.txt` + `auth_state.json` | 单一 `session.json` + `.session.lock`（升级后运行 `bili-dl auth login` 重新扫码即可，无需手动导出浏览器 `.txt`；SDK 仍保留 `Credential.from_netscape`） |
| 配置文件 | 扁平键名 `config.toml` | 带 `version = 1` 的分组结构（运行 `bili-dl config init --force` 或按上文示例迁移） |
| 默认命名与冲突 | 仅标题、可能覆盖旧文件 | `标题 [BVxxx]`（多 P 自动 `pN`）+ 默认 `skip` 防覆盖（需覆盖加 `--overwrite`） |

## 常见问题

### Windows 受控文件夹访问（CFA）拦截 FFmpeg

开启 Windows Defender「受控文件夹访问」时，未获放行的 FFmpeg 可能无法写入视频或音乐库，表现为 `No such file or directory` 或 `Bad file descriptor`。请在 **Windows 安全中心 → 勒索软件防护 → 受控文件夹访问 → 允许应用** 中放行对应的 FFmpeg 程序：Python/CLI 安装位于 `imageio-ffmpeg` 安装目录内，Windows 便携包位于解压目录下的 `_internal\bin\ffmpeg.exe`（或外部 `IMAGEIO_FFMPEG_EXE` 指定的路径）。

### Hi-Res / 杜比与音频编码

音频提取与整理全程 `-c:a copy` 原流封装为标准 MP4 容器（保留 B 站实际提供的 FLAC / E-AC-3 / AAC 原编码、采样率与位深），不做二次转码；最终可获取的音频规格取决于视频源与账号权限，播放高规格音频需要播放器支持对应编码。
