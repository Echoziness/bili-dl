// Product-first Web UI controller: auto-detect input, 视·音·文 primary actions, progressive sheets.

import { ApiError, connectEvents, getJson, postJson } from "./api.js";

const $ = (id) => document.getElementById(id);

const QUALITY_LABELS = { best: "最高可用", "4k": "4K 及以下", "1080p": "1080P 及以下", "720p": "720P 及以下" };
const CONFLICT_LABELS = { skip: "跳过已有", overwrite: "覆盖已有", rename: "自动重命名" };

const state = {
  app: null,
  stageLabels: {},
  quickMode: "video",
  themeChoice: "system",
  resolved: null,
  resolvedTarget: "",
  resolvedInput: "",
  parts: new Set(),
  hasSubtitles: false,
  digestCache: null,
  listCache: null,
  activeTask: null,
  finishedTask: null,
  sse: null,
  resolveTimer: null,
};

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2).toLowerCase(), v);
    else node.setAttribute(k, String(v));
  }
  for (const child of children.flat()) {
    if (child !== undefined && child !== null && child !== false) {
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function toast(msg, isErr = false) {
  const node = el("div", { class: `toast${isErr ? " is-err" : ""}` }, msg);
  $("toast-region").appendChild(node);
  setTimeout(() => node.remove(), 3500);
}

async function copyText(text, okMsg = "已复制到剪贴板") {
  try {
    await navigator.clipboard.writeText(text);
    toast(okMsg);
  } catch {
    toast("浏览器拒绝自动复制，请手动全选复制。", true);
  }
}

function fmtDur(sec) {
  if (typeof sec !== "number" || sec < 0) return "";
  const t = Math.round(sec);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  const p = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}

function fmtCount(n) {
  if (typeof n !== "number") return "-";
  return n >= 1e8 ? `${(n / 1e8).toFixed(2)}亿` : n >= 1e4 ? `${(n / 1e4).toFixed(1)}万` : String(n);
}

function isSafeCover(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" && (u.hostname === "hdslb.com" || u.hostname.endsWith(".hdslb.com"));
  } catch {
    return false;
  }
}

// ── Smart input classification (delegated to Core /api/classify) ──

let classifySeq = 0;

async function classifyRemote(raw) {
  const trimmed = raw.trim();
  if (!trimmed) return { kind: "empty", target: "", count: 0, text: "" };
  return postJson("/api/classify", { text: trimmed });
}

// ── Theme (System / Light / Dark) ─────────────────────────────────

function applyTheme(choice) {
  state.themeChoice = choice;
  localStorage.setItem("bili_dl_theme_v2", choice);
  const resolved = choice === "system"
    ? (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")
    : choice;
  document.documentElement.dataset.theme = resolved;
  document.querySelectorAll("[data-theme-choice]").forEach((b) => {
    b.classList.toggle("is-active", b.dataset.themeChoice === choice);
  });
}

function initTheme() {
  const saved = localStorage.getItem("bili_dl_theme_v2");
  applyTheme(saved === "light" || saved === "dark" ? saved : "system");
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (state.themeChoice === "system") applyTheme("system");
  });
}

// ── Preferences helpers ───────────────────────────────────────────

function getPrefs() {
  const quality = $("pref-quality").value;
  const conflict = $("pref-conflict").value;
  const output_dir = state.app?.mode?.allow_custom_paths
    ? ($("pref-output-dir").value.trim() || undefined)
    : undefined;
  return { quality, conflict, output_dir };
}

function updatePrefSummary() {
  const { quality, conflict } = getPrefs();
  $("pref-summary").textContent = `${QUALITY_LABELS[quality] || quality} · ${CONFLICT_LABELS[conflict] || conflict}`;
  $("video-action-hint").textContent = `${QUALITY_LABELS[quality] || quality} MP4，自动内嵌标题与封面`;
}

function partsSpec() {
  const pages = state.resolved?.video?.pages || [];
  if (pages.length <= 1 || state.parts.size === 0) return undefined;
  if (state.parts.size === pages.length) return "all";
  return Array.from(state.parts).sort((a, b) => a - b).join(",");
}

// ── Video Stage Rendering ─────────────────────────────────────────

function setStageActive(active) {
  document.body.classList.toggle("has-video", active);
  $("content-stage").classList.toggle("hidden", !active);
  $("clear-input-btn").classList.toggle("hidden", !$("omni-input").value.trim());
  if (!active) {
    state.resolved = null;
    state.resolvedTarget = "";
    state.resolvedInput = "";
    state.digestCache = null;
    $("digest-drawer").classList.add("hidden");
  }
}

function renderVideoCard() {
  const box = $("video-card");
  clear(box);
  if (!state.resolved) return;

  const { video, subtitles, subtitle_warning } = state.resolved;
  const tracks = (subtitles || []).flatMap((s) => s.tracks || []);
  state.hasSubtitles = tracks.length > 0;

  const subBtn = $("btn-dl-sub");
  subBtn.disabled = !state.hasSubtitles;
  subBtn.textContent = state.hasSubtitles ? "下载字幕 SRT" : "无在线字幕";
  $("text-action-hint").textContent = state.hasSubtitles
    ? `检测到 ${tracks.length} 条字幕轨，可整理字幕与热评`
    : "该视频无在线字幕，可整理元信息与热评";

  const coverWrap = el("div", { class: "cover-wrap" });
  if (isSafeCover(video.cover_url)) {
    coverWrap.appendChild(el("img", { class: "cover-img", src: video.cover_url, alt: video.title || "封面", referrerpolicy: "no-referrer" }));
  }
  const durText = fmtDur(video.duration_seconds);
  if (durText) coverWrap.appendChild(el("span", { class: "cover-dur" }, durText));

  const metaBits = [
    video.owner?.name || "",
    video.bvid,
    video.stats ? `播放 ${fmtCount(video.stats.view)}` : "",
    video.stats ? `收藏 ${fmtCount(video.stats.favorite)}` : "",
    video.stats ? `评论 ${fmtCount(video.stats.reply)}` : "",
  ].filter(Boolean);

  const tagRow = el("div", { class: "meta-line" });
  if (tracks.length > 0) {
    tagRow.appendChild(el("span", { class: "tag tag-accent" }, `字幕可用 · ${tracks[0].lan_doc || tracks[0].lan}`));
  } else if (subtitle_warning) {
    tagRow.appendChild(el("span", { class: "tag" }, `字幕：${subtitle_warning}`));
  } else {
    tagRow.appendChild(el("span", { class: "tag" }, "无在线字幕"));
  }
  if (video.pages?.length > 1) {
    tagRow.appendChild(el("span", { class: "tag" }, `共 ${video.pages.length} P`));
  }

  box.appendChild(
    el(
      "div",
      { class: "video-row" },
      coverWrap,
      el(
        "div",
        {},
        el("h2", { class: "video-title" }, video.title || video.bvid),
        el("div", { class: "meta-line" }, ...metaBits.map((m) => el("span", {}, m))),
        tagRow,
      ),
    ),
  );

  if (video.pages?.length > 1) {
    const allSel = state.parts.size === video.pages.length;
    box.appendChild(
      el(
        "div",
        { class: "parts-bar" },
        el(
          "div",
          { class: "parts-head" },
          el("span", {}, `分 P 选择（已选 ${state.parts.size} / ${video.pages.length}）`),
          el(
            "button",
            {
              type: "button",
              class: "text-link",
              onClick: () => {
                state.parts.clear();
                if (allSel) state.parts.add(video.pages[0].part);
                else video.pages.forEach((p) => state.parts.add(p.part));
                renderVideoCard();
              },
            },
            allSel ? "仅选 P1" : "全选所有分 P",
          ),
        ),
        el(
          "div",
          { class: "chips" },
          ...video.pages.map((p) =>
            el(
              "button",
              {
                type: "button",
                class: `chip${state.parts.has(p.part) ? " is-selected" : ""}`,
                onClick: () => {
                  if (state.parts.has(p.part)) {
                    if (state.parts.size > 1) state.parts.delete(p.part);
                  } else state.parts.add(p.part);
                  renderVideoCard();
                },
              },
              `P${p.part} · ${p.title || ""}`,
            ),
          ),
        ),
      ),
    );
  }
}

// ── Floating Dock, Account & QR ───────────────────────────────────

const dockView = { key: "", title: null, sub: null, progress: null, cancelBtn: null };

function fmtSpeed(bytesPerSec) {
  if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return "";
  if (bytesPerSec >= 1024 * 1024) return `${(bytesPerSec / (1024 * 1024)).toFixed(1)} MB/s`;
  return `${Math.max(1, Math.round(bytesPerSec / 1024))} KB/s`;
}

function renderDock() {
  const dock = $("task-dock");
  const task = state.activeTask || state.finishedTask;
  if (!task) {
    dock.classList.add("hidden");
    if (dockView.key) {
      clear(dock);
      dockView.key = "";
      dockView.title = dockView.sub = dockView.progress = dockView.cancelBtn = null;
    }
    return;
  }
  dock.classList.remove("hidden");

  const running = task.status === "running";
  const stage = state.stageLabels[task.stage] || task.stage || "";
  let sub = running ? `${stage}${task.detail ? ` · ${task.detail}` : ""}` : task.status;
  let pct = null;
  if (running && task.progress?.total > 0) {
    pct = Math.min(100, Math.round((task.progress.completed / task.progress.total) * 100));
    const speedText = fmtSpeed(task.progress.speed);
    sub = `${task.progress.label || stage} · ${pct}%${speedText ? ` · ${speedText}` : ""}`;
  } else if (!running && task.status === "partial") {
    const reason = task.error?.message ? `：${task.error.message}` : "";
    const saved = task.artifacts?.length ? `已保存 ${task.artifacts.length} 个文件，部分项失败` : "部分项未完成";
    sub = `${saved}${reason}`;
  } else if (!running && task.error?.message) {
    sub = `失败：${task.error.message}`;
  } else if (!running && task.artifacts?.[0]?.path) {
    sub = `已保存 ${task.artifacts.length} 个文件：${task.artifacts[0].path}`;
  }

  const firstPath = task.artifacts?.[0]?.path || "";
  const key = running
    ? `running:${task.id || ""}`
    : `done:${task.id || ""}:${task.status}:${firstPath}`;

  // Rebuild controls only when task identity or running/finished mode changes so high-frequency
  // SSE progress updates mutate text/bar in place without destroying the Cancel button mid-click.
  if (dockView.key !== key) {
    clear(dock);
    const titleEl = el("div", { class: "dock-title" });
    const subEl = el("div", { class: "dock-sub" });
    const actions = el("div", { class: "drawer-controls" });
    let cancelBtn = null;
    if (running) {
      cancelBtn = el(
        "button",
        {
          type: "button",
          class: "btn btn-danger btn-sm",
          onClick: () => {
            if (cancelBtn.disabled) return;
            cancelBtn.disabled = true;
            cancelBtn.textContent = "正在取消…";
            postJson("/api/tasks/cancel").catch((err) => {
              cancelBtn.disabled = false;
              cancelBtn.textContent = "取消";
              onApiErr(err);
            });
          },
        },
        "取消",
      );
      actions.appendChild(cancelBtn);
    } else {
      if (firstPath) {
        if (state.app?.mode?.desktop_shell) {
          actions.appendChild(el("button", { type: "button", class: "btn btn-primary btn-sm", onClick: () => postJson("/api/desktop/reveal", { path: firstPath }).catch(onApiErr) }, "打开文件夹"));
        }
        actions.appendChild(el("button", { type: "button", class: "btn btn-secondary btn-sm", onClick: () => copyText(firstPath, "已复制文件路径") }, "复制路径"));
      }
      actions.appendChild(el("button", { type: "button", class: "btn btn-ghost btn-sm", onClick: () => { state.finishedTask = null; renderDock(); } }, "关闭"));
    }
    dock.appendChild(el("div", { class: "dock-row" }, el("div", {}, titleEl, subEl), actions));
    const progressEl = running ? el("progress", { max: "100" }) : null;
    if (progressEl) dock.appendChild(progressEl);
    dockView.key = key;
    dockView.title = titleEl;
    dockView.sub = subEl;
    dockView.progress = progressEl;
    dockView.cancelBtn = cancelBtn;
  }

  dockView.title.textContent = task.label || "任务";
  dockView.sub.textContent = sub;
  if (dockView.progress) {
    if (pct !== null) {
      dockView.progress.max = 100;
      dockView.progress.value = pct;
    } else {
      dockView.progress.removeAttribute("value");
    }
  }
}

function renderKv(node, pairs) {
  clear(node);
  for (const [k, v] of pairs) {
    node.appendChild(el("dt", {}, k));
    node.appendChild(el("dd", {}, v));
  }
}

function renderQr(qr) {
  const box = $("qr-box");
  clear(box);
  if (!qr || qr.status === "idle") {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  if (qr.qr_svg?.startsWith("data:image/svg+xml;base64,")) {
    box.appendChild(el("img", { class: "qr-img", src: qr.qr_svg, alt: "登录二维码" }));
  }
  box.appendChild(el("div", { class: "muted-sm" }, qr.message || ""));
  if (["generating", "ready", "scanned"].includes(qr.status)) {
    box.appendChild(el("button", { type: "button", class: "btn btn-secondary btn-sm", onClick: () => postJson("/api/auth/qr/cancel").catch(onApiErr) }, "取消扫码"));
  }
}

function onApiErr(err) {
  if (err instanceof ApiError && err.status === 401 && err.code === "UNAUTHORIZED") {
    const dlg = $("unlock-dialog");
    $("unlock-desc").textContent = err.extra.requires_password
      ? "当前服务已启用访问口令保护，请输入口令继续。"
      : "本机会话已失效，请从终端打印的带令牌链接重新打开页面。";
    $("unlock-form").classList.toggle("hidden", !err.extra.requires_password);
    if (!dlg.open) dlg.showModal();
    return;
  }
  toast(err?.message || "操作失败", true);
}

async function refreshAuth() {
  const { auth } = await getJson("/api/auth/status");
  $("auth-label").textContent = auth.logged_in ? (auth.uname || "已登录") : "未登录";
  $("auth-dot").className = `dot ${auth.logged_in ? "is-ok" : "is-warn"}`;
  renderKv($("auth-detail"), [
    ["登录状态", auth.logged_in ? "已登录" : "未登录"],
    ["账号昵称", auth.uname || "-"],
    ["在线校验", auth.online_verified ? "已通过" : "本地缓存 / 未验证"],
    ["自动续期", auth.auto_renewal_enabled ? "已开启" : "未开启"],
  ]);
}

// ── Actions ───────────────────────────────────────────────────────

async function resolveVideo(target) {
  const clean = target.trim();
  if (!clean) return;
  const goBtn = $("go-btn");
  goBtn.disabled = true;
  goBtn.textContent = "…";
  try {
    const data = await postJson("/api/resolve", { target: clean });
    state.resolved = data;
    state.resolvedTarget = data.video.url || clean;
    state.resolvedInput = clean;
    state.parts = new Set(data.video.selected_parts || [1]);
    state.digestCache = null;
    $("digest-drawer").classList.add("hidden");
    $("smart-banner").classList.add("hidden");
    setStageActive(true);
    renderVideoCard();
  } catch (err) {
    onApiErr(err);
  } finally {
    goBtn.disabled = false;
    goBtn.textContent = "→";
  }
}

function runSingle(action, extra = {}) {
  const target = state.resolvedTarget || $("omni-input").value.trim();
  if (!target) return toast("请先粘贴视频链接或 BV 号", true);
  const { quality, conflict, output_dir } = getPrefs();
  postJson("/api/tasks/run", {
    target,
    action,
    quality,
    conflict,
    parts: partsSpec(),
    output_dir,
    ...extra,
  }).catch(onApiErr);
}

function runDigestPreview() {
  const target = state.resolvedTarget || $("omni-input").value.trim();
  if (!target) return toast("请先粘贴视频链接或 BV 号", true);
  const { conflict, output_dir } = getPrefs();
  postJson("/api/digest/preview", {
    target,
    comment_depth: $("digest-depth").value,
    format: $("digest-format").value,
    conflict,
    parts: partsSpec(),
    output_dir,
  }).catch(onApiErr);
}

function renderSmartBanner(info) {
  const banner = $("smart-banner");
  if (info.kind === "list") {
    banner.classList.remove("hidden");
    $("smart-banner-text").textContent = "识别为合集 / 收藏夹 / UP 主列表链接";
    const act = $("smart-banner-action");
    act.textContent = "提取清单 →";
    act.onclick = () => {
      $("list-input").value = info.target;
      $("batch-dialog").showModal();
      $("list-fetch-btn").click();
    };
    return;
  }
  if (info.kind === "batch") {
    banner.classList.remove("hidden");
    $("smart-banner-text").textContent = `识别到 ${info.count} 条链接或 BV 号`;
    const act = $("smart-banner-action");
    act.textContent = "进入批量队列 →";
    act.onclick = () => {
      $("batch-text").value = info.text;
      $("batch-dialog").showModal();
    };
    return;
  }
  banner.classList.add("hidden");
}

async function handleSmartInput(raw, { autoResolve = false } = {}) {
  $("clear-input-btn").classList.toggle("hidden", !raw.trim());
  const seq = ++classifySeq;
  let info;
  try {
    info = await classifyRemote(raw);
  } catch (err) {
    if (seq === classifySeq) onApiErr(err);
    return;
  }
  if (seq !== classifySeq) return;
  renderSmartBanner(info);
  if (autoResolve && info.kind === "video" && info.target !== state.resolvedTarget) {
    resolveVideo(info.target);
  }
}

// ── SSE & Bootstrap ───────────────────────────────────────────────

function startSse() {
  if (state.sse) state.sse.close();
  state.sse = connectEvents({
    snapshot: (s) => {
      state.activeTask = s.active_task || null;
      renderDock();
      renderQr(s.qr);
    },
    task_started: (t) => {
      state.activeTask = t;
      state.finishedTask = null;
      renderDock();
    },
    sdk_event: (evt) => {
      if (!state.activeTask) return;
      if (evt.event === "stage") { state.activeTask.stage = evt.stage; state.activeTask.detail = evt.detail || ""; }
      else if (evt.event === "progress") state.activeTask.progress = evt;
      else if (evt.event === "warning" && evt.message) toast(`提示：${evt.message}`);
      else if (evt.event === "artifact" && evt.artifact) state.activeTask.artifacts = [...(state.activeTask.artifacts || []), evt.artifact];
      renderDock();
    },
    task_finished: (t) => {
      state.activeTask = null;
      const inline = t.status === "succeeded" && Boolean(t.data?.digest_preview || t.data?.list_preview);
      state.finishedTask = inline ? null : t;
      renderDock();

      if (t.status === "succeeded" && t.data?.digest_preview) {
        const p = t.data.digest_preview;
        state.digestCache = p;
        $("digest-drawer").classList.remove("hidden");
        $("digest-stats").textContent = `${p.format.toUpperCase()} · ${p.char_count} 字符 · 字幕 ${p.subtitle_tracks} 轨 · 评论 ${p.comments_fetched} 条`;
        $("digest-content").textContent = p.content || "";
        $("digest-drawer").scrollIntoView({ behavior: "smooth", block: "nearest" });
        toast("AI 摘要已就绪，可直接一键复制给 AI");
      } else if (t.status === "succeeded" && t.data?.list_preview) {
        const l = t.data.list_preview;
        state.listCache = l;
        $("list-result").classList.remove("hidden");
        $("list-stats").textContent = `${l.title || "视频清单"} · 有效 ${l.valid_count} 条${l.invalid_count ? ` · 失效 ${l.invalid_count} 条` : ""}`;
        $("list-content").textContent = l.manifest || "";
        toast(`清单提取完成（${l.valid_count} 条有效）`);
      } else if (t.status === "partial") {
        toast(t.error?.message ? `部分完成：${t.error.message}` : "任务部分完成，请检查失败项", true);
      } else if (t.status === "failed") {
        toast(t.error?.message || "任务失败", true);
      } else if (t.status === "cancelled") {
        toast("任务已取消");
      } else {
        toast(t.status === "skipped" ? "目标文件已存在，已跳过" : "任务已完成");
      }
    },
    qr_state: (qr) => {
      renderQr(qr);
      if (qr.status === "succeeded") {
        toast(qr.message || "登录成功");
        refreshAuth().catch(() => {});
      }
    },
  });
}

async function bootstrap() {
  try {
    const st = await getJson("/api/state");
    state.app = st;
    state.stageLabels = st.stage_labels || {};
    if ($("unlock-dialog").open) $("unlock-dialog").close();

    $("pref-quality").value = st.config.defaults.quality;
    $("pref-conflict").value = st.config.defaults.conflict;
    $("pref-output-dir").value = st.config.custom_output_dir || "";
    $("comment-sort").value = st.config.defaults.comment_sort;
    $("pref-dir-wrap").classList.toggle("hidden", !st.mode.allow_custom_paths);
    const isDesktop = Boolean(st.mode.desktop_shell);
    $("pref-pick-dir-btn").classList.toggle("hidden", !isDesktop);
    $("pref-open-dir-btn").classList.toggle("hidden", !isDesktop);
    $("shutdown-section").classList.toggle("hidden", isDesktop || !st.mode.allow_remote_shutdown);
    updatePrefSummary();

    renderKv($("config-detail"), [
      ["版本", `bili-dl v${st.version}`],
      ["视频输出目录", st.config.output_dir],
      ["音频输出目录", st.config.audio_dir],
      ["配置文件", st.config.config_path],
      ["网络代理", st.config.proxy_label],
      ["运行模式", st.mode.loopback_only ? "本机回环 (127.0.0.1)" : "局域网受保护（目录只读锁死）"],
    ]);
    startSse();
    refreshAuth().catch(onApiErr);
  } catch (err) {
    onApiErr(err);
  }
}

// ── Event Binding ─────────────────────────────────────────────────

function bind() {
  $("brand-reset").addEventListener("click", () => {
    $("omni-input").value = "";
    $("smart-banner").classList.add("hidden");
    setStageActive(false);
    $("omni-input").focus();
  });

  // Dialog open/close
  $("open-batch-btn").addEventListener("click", () => $("batch-dialog").showModal());
  $("open-account-btn").addEventListener("click", () => $("account-dialog").showModal());
  $("open-settings-btn").addEventListener("click", () => $("settings-dialog").showModal());
  $("pref-edit-link").addEventListener("click", () => $("settings-dialog").showModal());
  $("btn-open-comments").addEventListener("click", () => $("comments-dialog").showModal());
  document.querySelectorAll("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.close)?.close());
  });
  document.querySelectorAll("dialog.sheet").forEach((dlg) => {
    dlg.addEventListener("click", (e) => { if (e.target === dlg && dlg.id !== "unlock-dialog") dlg.close(); });
  });

  // Omni input: auto-detect on paste, smart go on click/Enter
  const input = $("omni-input");
  input.addEventListener("paste", () => {
    setTimeout(() => handleSmartInput(input.value, { autoResolve: true }), 10);
  });
  input.addEventListener("input", () => {
    clearTimeout(state.resolveTimer);
    $("clear-input-btn").classList.toggle("hidden", !input.value.trim());
    state.resolveTimer = setTimeout(() => {
      handleSmartInput(input.value, { autoResolve: false });
    }, 120);
  });
  const submitOmni = async () => {
    clearTimeout(state.resolveTimer);
    let info;
    try {
      info = await classifyRemote(input.value);
    } catch (err) {
      return onApiErr(err);
    }
    if (info.kind === "empty") return toast("请先粘贴视频链接或 BV 号", true);
    if (info.kind === "list" || info.kind === "batch") {
      renderSmartBanner(info);
      return $("smart-banner-action").click();
    }
    if (!document.body.classList.contains("has-video") || state.resolvedInput !== info.target) {
      resolveVideo(info.target);
    } else if (state.quickMode === "digest") {
      runDigestPreview();
    } else {
      runSingle("media", { mode: state.quickMode });
    }
  };
  $("go-btn").addEventListener("click", submitOmni);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") submitOmni(); });

  $("paste-btn").addEventListener("click", async () => {
    try {
      const txt = await navigator.clipboard.readText();
      if (!txt.trim()) return toast("剪贴板为空");
      input.value = txt.trim();
      handleSmartInput(input.value, { autoResolve: true });
    } catch {
      toast("请按 Ctrl+V 直接粘贴到输入框");
      input.focus();
    }
  });
  $("clear-input-btn").addEventListener("click", () => {
    input.value = "";
    $("smart-banner").classList.add("hidden");
    setStageActive(false);
    input.focus();
  });

  // Hero quick-mode pills
  $("quick-mode-pills").addEventListener("click", (e) => {
    const p = e.target.closest(".q-pill");
    if (!p) return;
    state.quickMode = p.dataset.quick;
    $("quick-mode-pills").querySelectorAll(".q-pill").forEach((n) => n.classList.toggle("is-active", n === p));
  });

  // Primary 视·音·文 actions
  $("btn-dl-video").addEventListener("click", () => runSingle("media", { mode: "video" }));
  $("btn-dl-all").addEventListener("click", () => runSingle("media", { mode: "all" }));
  $("btn-dl-cover").addEventListener("click", () => runSingle("cover"));
  $("btn-dl-audio").addEventListener("click", () => runSingle("media", { mode: "audio" }));
  $("btn-dl-sub").addEventListener("click", () => runSingle("subtitle"));
  $("btn-digest-preview").addEventListener("click", runDigestPreview);
  $("digest-regen-btn").addEventListener("click", runDigestPreview);

  $("digest-copy-btn").addEventListener("click", () => {
    if (state.digestCache?.content) copyText(state.digestCache.content, "已复制完整摘要，可直接粘贴给 AI");
  });
  $("digest-save-btn").addEventListener("click", async () => {
    if (!state.digestCache?.cache_id) return;
    const { conflict, output_dir } = getPrefs();
    try {
      const r = await postJson("/api/digest/save", {
        cache_id: state.digestCache.cache_id,
        format: $("digest-format").value,
        conflict,
        output_dir,
      });
      toast(r.task_result?.artifacts?.[0] ? `已保存：${r.task_result.artifacts[0].path}` : "已保存");
    } catch (e) { onApiErr(e); }
  });

  $("btn-run-comments").addEventListener("click", () => {
    const extra = { sort: $("comment-sort").value, with_replies: $("comment-replies").checked };
    const lim = $("comment-limit").value.trim();
    if (lim) extra.limit = Number(lim);
    $("comments-dialog").close();
    runSingle("comments", extra);
  });

  // Batch & list dialog
  $("list-fetch-btn").addEventListener("click", () => {
    const target = $("list-input").value.trim();
    if (!target) return toast("请输入合集、收藏夹或 UP 主链接", true);
    const { output_dir } = getPrefs();
    postJson("/api/tasks/list", { target, max_items: Number($("list-max").value), output_dir }).catch(onApiErr);
  });
  $("list-fill-btn").addEventListener("click", () => {
    if (!state.listCache?.manifest) return;
    $("batch-text").value = state.listCache.manifest;
    toast("已填入批量队列，可按需删减条目");
  });
  $("list-save-btn").addEventListener("click", async () => {
    if (!state.listCache?.cache_id) return;
    const { conflict, output_dir } = getPrefs();
    try {
      const r = await postJson("/api/tasks/list/save", { cache_id: state.listCache.cache_id, conflict, output_dir });
      toast(r.task_result?.artifacts?.[0] ? `清单已保存：${r.task_result.artifacts[0].path}` : "清单已保存");
    } catch (e) { onApiErr(e); }
  });
  $("batch-run-btn").addEventListener("click", () => {
    const text = $("batch-text").value;
    if (!text.trim()) return toast("批量队列不能为空", true);
    const [action, mode] = $("batch-action").value.split(":");
    const { quality, conflict, output_dir } = getPrefs();
    $("batch-dialog").close();
    postJson("/api/tasks/run", { action, mode, text, quality, conflict, output_dir }).catch(onApiErr);
  });
  $("batch-clear-btn").addEventListener("click", () => { $("batch-text").value = ""; });

  // Settings & theme
  const persistPrefs = async (extra = {}) => {
    updatePrefSummary();
    if (!state.app?.mode?.loopback_only) return;
    const { quality, conflict, output_dir } = getPrefs();
    try {
      const saved = await postJson("/api/preferences", {
        quality,
        conflict,
        output_dir: output_dir ?? "",
        ...extra,
      });
      if (state.app?.config) {
        state.app.config.output_dir = saved.output_dir;
        state.app.config.custom_output_dir = saved.custom_output_dir;
      }
      toast("偏好已保存");
    } catch (err) {
      onApiErr(err);
    }
  };
  $("pref-quality").addEventListener("change", () => persistPrefs());
  $("pref-conflict").addEventListener("change", () => persistPrefs());
  $("pref-output-dir").addEventListener("change", () => persistPrefs());
  $("pref-pick-dir-btn").addEventListener("click", async () => {
    try {
      const initial_dir = $("pref-output-dir").value.trim() || state.app?.config?.output_dir || "";
      const res = await postJson("/api/desktop/pick-dir", { initial_dir });
      if (res.path) {
        $("pref-output-dir").value = res.path;
        await persistPrefs({ output_dir: res.path });
      }
    } catch (err) {
      onApiErr(err);
    }
  });
  $("pref-open-dir-btn").addEventListener("click", () => {
    const dir = $("pref-output-dir").value.trim() || state.app?.config?.output_dir || "";
    if (!dir) return;
    postJson("/api/desktop/reveal", { path: dir }).catch(onApiErr);
  });
  $("theme-seg").addEventListener("click", (e) => {
    const b = e.target.closest("[data-theme-choice]");
    if (b) applyTheme(b.dataset.themeChoice);
  });

  // Account & shutdown
  $("auth-refresh-btn").addEventListener("click", () => refreshAuth().then(() => toast("已刷新")).catch(onApiErr));
  $("qr-start-btn").addEventListener("click", () => postJson("/api/auth/qr/start").catch(onApiErr));
  $("auth-logout-btn").addEventListener("click", () => postJson("/api/auth/logout").then(() => { toast("已退出登录"); return refreshAuth(); }).catch(onApiErr));
  $("shutdown-btn").addEventListener("click", () => postJson("/api/shutdown").then(() => { $("settings-dialog").close(); toast("服务已关闭，可关闭此标签页"); state.sse?.close(); }).catch(onApiErr));

  // Password unlock
  $("unlock-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("unlock-error").classList.add("hidden");
    try {
      await postJson("/api/session", { password: $("unlock-password").value });
      $("unlock-password").value = "";
      await bootstrap();
    } catch (err) {
      $("unlock-error").textContent = err?.message || "口令错误";
      $("unlock-error").classList.remove("hidden");
    }
  });
}

initTheme();
bind();
bootstrap();
