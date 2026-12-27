# Security Policy

## Supported Versions

安全修复仅针对当前最新的 `1.5.x` 稳定版本发布：

| Version | Supported |
| ------- | --------- |
| 1.5.x   | Yes       |
| < 1.5   | No        |

## Local Session & Transport Security Model

- **凭证隔离存储**：扫码登录会话保存在独立于 `config.toml` 的本机状态目录 `session.json` 中（Windows 使用当前用户原生 DPAPI 加密封装；macOS / Linux 使用目录 `0o700`、文件与锁文件 `0o600` 权限）。
- **无明文泄露**：`Credential.__repr__`、错误提示、CLI/Web/TUI 输出及发布构建产物均严禁输出 Cookie、续期 token、签名 URL 或响应正文；`yt-dlp` 兼容回退仅通过内存 `cookiejar` 传递会话，不落盘 Netscape Cookie 文件。
- **强制系统 TLS 校验**：全部认证、API、CDN 与媒体请求均强制验证系统证书链，全栈不提供关闭证书校验的开关。
- **最小凭证暴露面**：仅对 `bilibili.com` 及其子域发送登录 Cookie；短链跳转、CDN 音视频流、字幕与封面拉取均使用无 Cookie 客户端。
- **本地 Web 安全边界**：默认仅监听 `127.0.0.1` 回环地址，并启用令牌鉴权与 `Origin` / `Host` 校验。

## Reporting a Vulnerability

**请勿在公开 Issue 或 Pull Request 中披露安全漏洞细节。**

如发现安全隐患（例如凭证泄露、本地提权、CSRF/SSRF、路径穿越或供应链完整性问题），请通过以下私密渠道报告：

- 首选：[GitHub Private Vulnerability Reporting](https://github.com/Echoziness/bili-dl/security/advisories/new)

报告时请尽量附上受影响版本、复现步骤与潜在影响范围。收到报告后会尽快评估并在修复发布前与你同步进展。
