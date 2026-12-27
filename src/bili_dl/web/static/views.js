// Pure state-driven DOM views for the bili-dl Web UI.

import {
  $,
  CONFLICT_LABELS,
  QUALITY_LABELS,
  clear,
  copyText,
  el,
  fmtCount,
  fmtDur,
  fmtSpeed,
  getPrefs,
  isSafeCover,
  setState,
  store,
} from "./store.js";

const dockView = { key: "", title: null, sub: null, progress: null, cancelBtn: null };

export function renderKv(node, pairs) {
  clear(node);
  for (const [k, v] of pairs) {
    node.appendChild(el("dt", {}, k));
    node.appendChild(el("dd", {}, v));
  }
}

export function renderPrefSummary() {
  const { quality, conflict } = getPrefs();
  $("pref-summary").textContent = `${QUALITY_LABELS[quality] || quality} · ${CONFLICT_LABELS[conflict] || conflict}`;
  $("video-action-hint").textContent = `${QUALITY_LABELS[quality] || quality} MP4，自动内嵌标题与封面`;
}

export function renderQuickMode() {
  $("quick-mode-pills").querySelectorAll(".q-pill").forEach((n) => {
    n.classList.toggle("is-active", n.dataset.quick === store.quickMode);
  });
}

export function renderStage() {
  const active = Boolean(store.resolved);
  document.body.classList.toggle("has-video", active);
  $("content-stage").classList.toggle("hidden", !active);
  $("clear-input-btn").classList.toggle("hidden", !$("omni-input").value.trim());
  $("digest-drawer").classList.toggle("hidden", !store.digestCache);
}

export function renderVideoCard() {
  const box = $("video-card");
  clear(box);
  if (!store.resolved) return;

  const { video, subtitles, subtitle_warning } = store.resolved;
  const tracks = (subtitles || []).flatMap((s) => s.tracks || []);
  const hasSubtitles = tracks.length > 0;
  store.hasSubtitles = hasSubtitles;

  const subBtn = $("btn-dl-sub");
  subBtn.disabled = !hasSubtitles;
  subBtn.textContent = hasSubtitles ? "下载字幕 SRT" : "无在线字幕";
  $("text-action-hint").textContent = hasSubtitles
    ? `检测到 ${tracks.length} 条字幕轨，可整理字幕与热评`
    : "该视频无在线字幕，可整理元信息与热评";

  const coverWrap = el("div", { class: "cover-wrap" });
  if (isSafeCover(video.cover_url)) {
    coverWrap.appendChild(
      el("img", {
        class: "cover-img",
        src: video.cover_url,
        alt: video.title || "封面",
        referrerpolicy: "no-referrer",
      }),
    );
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
    const allSel = store.parts.size === video.pages.length;
    box.appendChild(
      el(
        "div",
        { class: "parts-bar" },
        el(
          "div",
          { class: "parts-head" },
          el("span", {}, `分 P 选择（已选 ${store.parts.size} / ${video.pages.length}）`),
          el(
            "button",
            {
              type: "button",
              class: "text-link",
              onClick: () => {
                const next = new Set(allSel ? [video.pages[0].part] : video.pages.map((p) => p.part));
                setState({ parts: next });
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
                class: `chip${store.parts.has(p.part) ? " is-selected" : ""}`,
                onClick: () => {
                  const next = new Set(store.parts);
                  if (next.has(p.part)) {
                    if (next.size > 1) next.delete(p.part);
                  } else {
                    next.add(p.part);
                  }
                  setState({ parts: next });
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

export function renderDock({ onCancelTask, onRevealPath }) {
  const dock = $("task-dock");
  const task = store.activeTask || store.finishedTask;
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
  const stage = store.stageLabels[task.stage] || task.stage || "";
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
            onCancelTask().catch(() => {
              cancelBtn.disabled = false;
              cancelBtn.textContent = "取消";
            });
          },
        },
        "取消",
      );
      actions.appendChild(cancelBtn);
    } else {
      if (firstPath) {
        if (store.app?.mode?.desktop_shell) {
          actions.appendChild(
            el(
              "button",
              { type: "button", class: "btn btn-primary btn-sm", onClick: () => onRevealPath(firstPath) },
              "打开文件夹",
            ),
          );
        }
        actions.appendChild(
          el(
            "button",
            { type: "button", class: "btn btn-secondary btn-sm", onClick: () => copyText(firstPath, "已复制文件路径") },
            "复制路径",
          ),
        );
      }
      actions.appendChild(
        el(
          "button",
          { type: "button", class: "btn btn-ghost btn-sm", onClick: () => setState({ finishedTask: null }) },
          "关闭",
        ),
      );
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

export function renderQr({ onCancelQr }) {
  const qr = store.qr;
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
    box.appendChild(
      el(
        "button",
        { type: "button", class: "btn btn-secondary btn-sm", onClick: onCancelQr },
        "取消扫码",
      ),
    );
  }
}

export function renderAuth() {
  const auth = store.auth;
  if (!auth) return;
  $("auth-label").textContent = auth.logged_in ? (auth.uname || "已登录") : "未登录";
  $("auth-dot").className = `dot ${auth.logged_in ? "is-ok" : "is-warn"}`;
  renderKv($("auth-detail"), [
    ["登录状态", auth.logged_in ? "已登录" : "未登录"],
    ["账号昵称", auth.uname || "-"],
    ["在线校验", auth.online_verified ? "已通过" : "本地缓存 / 未验证"],
    ["自动续期", auth.auto_renewal_enabled ? "已开启" : "未开启"],
  ]);
}

export function renderAppConfig() {
  const st = store.app;
  if (!st) return;
  $("pref-quality").value = st.config.defaults.quality;
  $("pref-conflict").value = st.config.defaults.conflict;
  $("pref-output-dir").value = st.config.custom_output_dir || "";
  $("comment-sort").value = st.config.defaults.comment_sort;
  $("pref-dir-wrap").classList.toggle("hidden", !st.mode.allow_custom_paths);
  const isDesktop = Boolean(st.mode.desktop_shell);
  $("pref-pick-dir-btn").classList.toggle("hidden", !isDesktop);
  $("pref-open-dir-btn").classList.toggle("hidden", !isDesktop);
  $("shutdown-section").classList.toggle("hidden", isDesktop || !st.mode.allow_remote_shutdown);
  renderPrefSummary();

  renderKv($("config-detail"), [
    ["版本", `bili-dl v${st.version}`],
    ["视频输出目录", st.config.output_dir],
    ["音频输出目录", st.config.audio_dir],
    ["配置文件", st.config.config_path],
    ["网络代理", st.config.proxy_label],
    ["运行模式", st.mode.loopback_only ? "本机回环 (127.0.0.1)" : "局域网受保护（目录只读锁死）"],
  ]);
}

export function renderSmartBanner() {
  const info = store.smartInfo;
  const banner = $("smart-banner");
  if (info?.kind === "list") {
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
  if (info?.kind === "batch") {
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

export function renderDigestDrawer() {
  const p = store.digestCache;
  $("digest-drawer").classList.toggle("hidden", !p);
  if (!p) return;
  $("digest-stats").textContent = `${p.format.toUpperCase()} · ${p.char_count} 字符 · 字幕 ${p.subtitle_tracks} 轨 · 评论 ${p.comments_fetched} 条`;
  $("digest-content").textContent = p.content || "";
}

export function renderListResult() {
  const l = store.listCache;
  $("list-result").classList.toggle("hidden", !l);
  if (!l) return;
  $("list-stats").textContent = `${l.title || "视频清单"} · 有效 ${l.valid_count} 条${l.invalid_count ? ` · 失效 ${l.invalid_count} 条` : ""}`;
  $("list-content").textContent = l.manifest || "";
}

export function showUnlockDialog(err) {
  const dlg = $("unlock-dialog");
  $("unlock-desc").textContent = err.extra?.requires_password
    ? "当前服务已启用访问口令保护，请输入口令继续。"
    : "本机会话已失效，请从终端打印的带令牌链接重新打开页面。";
  $("unlock-form").classList.toggle("hidden", !err.extra?.requires_password);
  if (!dlg.open) dlg.showModal();
}
