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

const dockView = {
  key: "",
  panelKey: "",
  header: null,
  title: null,
  sub: null,
  progress: null,
  cancelBtn: null,
  panel: null,
};

const STATUS_LABELS = {
  queued: "等待中",
  running: "进行中",
  succeeded: "已完成",
  skipped: "已跳过",
  partial: "部分完成",
  cancelled: "已取消",
  failed: "失败",
};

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
  const activeVideo = Boolean(store.resolved);
  const activeSearch = Boolean(store.searchState) && !activeVideo;
  document.body.classList.toggle("has-video", activeVideo);
  document.body.classList.toggle("has-search", activeSearch);
  $("content-stage").classList.toggle("hidden", !activeVideo);
  $("search-stage")?.classList.toggle("hidden", !activeSearch);
  $("clear-input-btn").classList.toggle("hidden", !$("omni-input").value.trim());
  $("digest-drawer").classList.toggle("hidden", !store.digestCache);
}

export function renderSearchStage({ onPickVideo, onPickUser, onPickCollection, onSwitchTab }) {
  const box = $("search-stage");
  if (!box) return;
  const st = store.searchState;
  if (!st || store.resolved) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  $("search-back-btn").classList.toggle("hidden", !store.searchPrev);
  $("search-title").textContent = st.title || "检索结果";
  const countText = `${st.items.length} 条` + (st.total_count != null ? ` / 共 ${st.total_count} 条` : "");
  $("search-meta").textContent = st.truncated ? `${countText} · 已截断` : countText;

  const isSpace = st.scope?.kind === "space";
  const tabs = $("search-type-tabs");
  clear(tabs);
  const tabDefs = isSpace
    ? [
        ["collection", "合集与系列"],
        ["video", "空间投稿"],
      ]
    : [
        ["video", "视频"],
        ["user", "UP 主"],
      ];
  for (const [val, label] of tabDefs) {
    tabs.appendChild(
      el(
        "button",
        {
          type: "button",
          class: `q-pill${st.result_kind === val ? " is-active" : ""}`,
          onClick: () => onSwitchTab(val),
        },
        label,
      ),
    );
  }

  const sortSel = $("search-sort");
  const showSort = st.result_kind !== "collection";
  sortSel.classList.toggle("hidden", !showSort);
  if (showSort) {
    clear(sortSel);
    const opts =
      st.result_kind === "user"
        ? [
            ["default", "默认排序"],
            ["views", "粉丝最多"],
          ]
        : [
            ["default", isSpace ? "最新发布" : "综合排序"],
            ["newest", "最新发布"],
            ["views", "播放最多"],
            ["favorites", "收藏最多"],
          ];
    for (const [val, label] of opts) {
      const opt = el("option", { value: val }, label);
      if (val === st.reqSort) opt.selected = true;
      sortSel.appendChild(opt);
    }
  }

  const spaceBar = $("search-space-bar");
  spaceBar.classList.toggle("hidden", !isSpace);
  if (isSpace) {
    $("search-space-keyword").value = st.reqKeyword || "";
  }

  const listEl = $("search-list");
  clear(listEl);
  if (!st.items.length) {
    listEl.appendChild(el("div", { class: "search-empty" }, "没有找到匹配内容，换个关键词试试。"));
    return;
  }

  for (const item of st.items) {
    if (item.kind === "user") {
      const av = el("div", { class: "search-avatar" });
      if (isSafeCover(item.avatar_url)) {
        av.appendChild(el("img", { src: item.avatar_url, alt: item.uname, referrerpolicy: "no-referrer" }));
      } else {
        av.textContent = (item.uname || "U").slice(0, 1);
      }
      const meta = [
        `UID ${item.mid}`,
        item.fans != null ? `粉丝 ${fmtCount(item.fans)}` : "",
        item.videos != null ? `投稿 ${item.videos}` : "",
      ].filter(Boolean).join(" · ");
      listEl.appendChild(
        el(
          "button",
          { type: "button", class: "search-item is-user", onClick: () => onPickUser(item) },
          av,
          el(
            "div",
            { class: "search-item-body" },
            el("div", { class: "search-item-title" }, item.uname),
            el("div", { class: "search-item-meta" }, meta),
            item.sign ? el("div", { class: "search-item-meta" }, item.sign) : null,
          ),
        ),
      );
    } else if (item.kind === "collection" || item.kind === "series") {
      const thumb = el("div", { class: "search-thumb" });
      if (isSafeCover(item.cover_url)) {
        thumb.appendChild(el("img", { class: "cover-img", src: item.cover_url, alt: item.title, referrerpolicy: "no-referrer" }));
      }
      if (item.total_count != null) {
        thumb.appendChild(el("span", { class: "cover-dur" }, `${item.total_count} 集`));
      }
      const kindLbl = item.kind === "series" ? "系列" : "合集";
      listEl.appendChild(
        el(
          "button",
          { type: "button", class: "search-item", onClick: () => onPickCollection(item) },
          thumb,
          el(
            "div",
            { class: "search-item-body" },
            el("div", { class: "search-item-title" }, item.title),
            el("div", { class: "search-item-meta" }, `${kindLbl} · 点选提取批量清单`),
          ),
        ),
      );
    } else {
      const thumb = el("div", { class: "search-thumb" });
      if (isSafeCover(item.cover_url)) {
        thumb.appendChild(el("img", { class: "cover-img", src: item.cover_url, alt: item.title, referrerpolicy: "no-referrer" }));
      }
      const dur = fmtDur(item.duration_seconds);
      if (dur) thumb.appendChild(el("span", { class: "cover-dur" }, dur));
      const meta = [
        item.owner_name || "",
        item.play_count != null ? `播放 ${fmtCount(item.play_count)}` : "",
        item.bvid,
      ].filter(Boolean).join(" · ");
      listEl.appendChild(
        el(
          "button",
          { type: "button", class: "search-item", onClick: () => onPickVideo(item) },
          thumb,
          el(
            "div",
            { class: "search-item-body" },
            el("div", { class: "search-item-title" }, item.title),
            el("div", { class: "search-item-meta" }, meta),
          ),
        ),
      );
    }
  }
}

export function renderVideoCard() {
  const box = $("video-card");
  clear(box);
  if (!store.resolved) return;

  const { video, subtitles, subtitle_warning } = store.resolved;
  const tracks = (subtitles || []).flatMap((s) => s.tracks || []);
  const hasSubtitles = tracks.length > 0;

  const subBtn = $("btn-dl-sub");
  subBtn.disabled = !hasSubtitles;
  subBtn.textContent = hasSubtitles ? "下载字幕 SRT" : "无在线字幕";
  $("text-action-hint").textContent = hasSubtitles
    ? `检测到 ${tracks.length} 条字幕轨：简介 + 时间轴字幕 + 精选热评，可直读归档或一键复制给 AI`
    : "该视频无在线字幕，可整理简介与精选热评，直读归档或复制给 AI";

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

function describeFinishedTask(task) {
  if (task.status === "partial") {
    const reason = task.error?.message ? `：${task.error.message}` : "";
    const saved = task.artifacts?.length ? `已保存 ${task.artifacts.length} 个文件，部分项失败` : "部分项未完成";
    return `${saved}${reason}`;
  }
  if (task.error?.message) return `失败：${task.error.message}`;
  if (task.artifacts?.[0]?.path) return `已保存 ${task.artifacts.length} 个文件：${task.artifacts[0].path}`;
  return STATUS_LABELS[task.status] || task.status;
}

function queueSectionHead(title, btnText, onClick) {
  return el(
    "div",
    { class: "queue-section-head" },
    el("span", {}, title),
    el("button", { type: "button", class: "text-link", onClick }, btnText),
  );
}

function queueItemRow(title, sub, actionEl) {
  return el(
    "div",
    { class: "queue-item" },
    el(
      "div",
      { class: "queue-item-main" },
      el("div", { class: "queue-item-title" }, title),
      el("div", { class: "queue-item-sub" }, sub),
    ),
    actionEl,
  );
}

function buildQueuePanel({ q, onCancelTask, onRevealPath, onClearHistory }) {
  const panel = el("div", { class: "queue-panel" });
  const maxQueued = 10;

  if (q.running.length + q.queued.length > 0) {
    panel.appendChild(
      queueSectionHead(
        `活动队列（运行 ${q.running.length} · 排队 ${q.queued.length}）`,
        "取消全部",
        () => onCancelTask({ all: true }),
      ),
    );
    for (const item of q.running) {
      panel.appendChild(
        queueItemRow(
          item.label || item.target,
          "正在执行",
          el("button", { type: "button", class: "btn btn-danger btn-sm", onClick: () => onCancelTask({ taskId: item.id }) }, "取消"),
        ),
      );
    }
    for (const item of q.queued.slice(0, maxQueued)) {
      panel.appendChild(
        queueItemRow(
          item.label || item.target,
          "排队等待",
          el("button", { type: "button", class: "btn btn-ghost btn-sm", onClick: () => onCancelTask({ taskId: item.id }) }, "移除"),
        ),
      );
    }
    if (q.queued.length > maxQueued) {
      panel.appendChild(el("div", { class: "queue-more" }, `还有 ${q.queued.length - maxQueued} 项排队等待…`));
    }
  }

  if (q.history.length > 0) {
    panel.appendChild(queueSectionHead(`最近记录（${q.history.length}）`, "清空记录", onClearHistory));
    for (const item of q.history.slice(0, 6)) {
      const path = item.artifacts?.[0]?.path || "";
      const btn = path
        ? (store.app?.mode?.desktop_shell
          ? el("button", { type: "button", class: "btn btn-secondary btn-sm", onClick: () => onRevealPath(path) }, "打开")
          : el("button", { type: "button", class: "btn btn-ghost btn-sm", onClick: () => copyText(path, "已复制文件路径") }, "复制"))
        : null;
      panel.appendChild(queueItemRow(item.label || item.target, describeFinishedTask(item), btn));
    }
  }
  return panel;
}

export function renderDock({ onCancelTask, onRevealPath, onClearHistory }) {
  const dock = $("task-dock");
  const q = store.queue;
  const active = q.running[0] || null;
  const latest = q.history[0] || null;
  const hasQueued = q.queued.length > 0;
  const showLatest = Boolean(latest && latest.id !== store.dockDismissedId);
  const task = active || (hasQueued ? q.queued[0] : (showLatest ? latest : null));

  if (!task && !store.queueExpanded) {
    dock.classList.add("hidden");
    if (dockView.key || dockView.panelKey) {
      clear(dock);
      dockView.key = dockView.panelKey = "";
      dockView.header = dockView.title = dockView.sub = dockView.progress = dockView.cancelBtn = dockView.panel = null;
    }
    return;
  }
  if (!task) {
    setState({ queueExpanded: false });
    return;
  }
  dock.classList.remove("hidden");

  const running = task.status === "running";
  const queuedOnly = task.status === "queued";
  const stage = store.stageLabels[task.stage] || task.stage || "";
  let sub = running ? `${stage}${task.detail ? ` · ${task.detail}` : ""}` : describeFinishedTask(task);
  let pct = null;
  if (running && task.progress?.total > 0) {
    pct = Math.min(100, Math.round((task.progress.completed / task.progress.total) * 100));
    const speedText = fmtSpeed(task.progress.speed);
    sub = `${task.progress.label || stage} · ${pct}%${speedText ? ` · ${speedText}` : ""}`;
  } else if (queuedOnly) {
    sub = "排队等待执行…";
  }

  const firstPath = task.artifacts?.[0]?.path || "";
  const totalInQueue = q.queued.length;
  const showQueueToggle = totalInQueue > 0 || q.history.length > 1 || (running && q.history.length > 0);
  const key = running
    ? `running:${task.id}:${totalInQueue}:${store.queueExpanded ? 1 : 0}:${showQueueToggle ? 1 : 0}`
    : `done:${task.id}:${task.status}:${firstPath}:${totalInQueue}:${store.queueExpanded ? 1 : 0}:${showQueueToggle ? 1 : 0}`;

  // Rebuild header controls only when structural state changes so high-frequency SSE
  // progress updates mutate text/bar in place without destroying the Cancel button mid-click.
  if (dockView.key !== key) {
    const header = el("div");
    const titleEl = el("div", { class: "dock-title" });
    const subEl = el("div", { class: "dock-sub" });
    const actions = el("div", { class: "drawer-controls" });
    let cancelBtn = null;

    if (showQueueToggle) {
      const label = totalInQueue > 0
        ? (store.queueExpanded ? `收起队列 (${totalInQueue})` : `排队 ${totalInQueue}`)
        : (store.queueExpanded ? "收起记录" : `记录 ${q.history.length}`);
      actions.appendChild(
        el(
          "button",
          {
            type: "button",
            class: "btn btn-secondary btn-sm",
            onClick: () => setState({ queueExpanded: !store.queueExpanded }),
          },
          label,
        ),
      );
    }

    if (running || queuedOnly) {
      cancelBtn = el(
        "button",
        {
          type: "button",
          class: "btn btn-danger btn-sm",
          onClick: () => {
            if (cancelBtn.disabled) return;
            cancelBtn.disabled = true;
            cancelBtn.textContent = "正在取消…";
            onCancelTask({ taskId: task.id }).catch(() => {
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
          {
            type: "button",
            class: "btn btn-ghost btn-sm",
            onClick: () => setState({ dockDismissedId: task.id, queueExpanded: false }),
          },
          "关闭",
        ),
      );
    }
    header.appendChild(el("div", { class: "dock-row" }, el("div", {}, titleEl, subEl), actions));
    const progressEl = running ? el("progress", { max: "100" }) : null;
    if (progressEl) header.appendChild(progressEl);

    if (dockView.header && dockView.header.parentNode === dock) {
      dock.replaceChild(header, dockView.header);
    } else {
      clear(dock);
      dock.appendChild(header);
      dockView.panel = null;
      dockView.panelKey = "";
    }
    dockView.key = key;
    dockView.header = header;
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

  const panelKey = store.queueExpanded
    ? `open:${q.running.map((x) => x.id).join(",")}|${q.queued.map((x) => x.id).join(",")}|${q.history.slice(0, 6).map((x) => `${x.id}:${x.status}`).join(",")}`
    : "closed";
  if (dockView.panelKey !== panelKey) {
    if (dockView.panel && dockView.panel.parentNode === dock) {
      dock.removeChild(dockView.panel);
    }
    dockView.panel = null;
    if (store.queueExpanded) {
      dockView.panel = buildQueuePanel({ q, onCancelTask, onRevealPath, onClearHistory });
      dock.appendChild(dockView.panel);
    }
    dockView.panelKey = panelKey;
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
  if ($("pref-audio-dir")) $("pref-audio-dir").value = st.config.custom_audio_dir || "";
  if ($("pref-doc-dir")) $("pref-doc-dir").value = st.config.custom_doc_dir || "";
  $("comment-sort").value = st.config.defaults.comment_sort;
  $("pref-dir-wrap").classList.toggle("hidden", !st.mode.allow_custom_paths);
  const isDesktop = Boolean(st.mode.desktop_shell);
  document.querySelectorAll("[data-pick-dir], [data-open-dir]").forEach((btn) => {
    btn.classList.toggle("hidden", !isDesktop);
  });
  $("shutdown-section").classList.toggle("hidden", isDesktop || !st.mode.allow_remote_shutdown);
  renderPrefSummary();

  renderKv($("config-detail"), [
    ["版本", `bili-dl v${st.version}`],
    ["视频输出目录", st.config.output_dir],
    ["音频输出目录", st.config.audio_dir],
    ["文稿输出目录", st.config.doc_dir || st.config.output_dir],
    ["配置文件", st.config.config_path],
    ["网络代理", st.config.proxy_label],
    ["运行模式", st.mode.loopback_only ? "本机回环 (127.0.0.1)" : "局域网受保护（目录只读锁死）"],
  ]);
}

export function renderSmartBanner({ onRunSearch, onOpenScope } = {}) {
  const info = store.smartInfo;
  const banner = $("smart-banner");
  if (info?.kind === "query") {
    banner.classList.remove("hidden");
    $("smart-banner-text").textContent = `按回车搜索全站视频或 UP 主：“${info.target}”`;
    const act = $("smart-banner-action");
    act.textContent = "立即搜索 →";
    act.onclick = () => onRunSearch?.(info.target);
    return;
  }
  if (info?.kind === "scope") {
    banner.classList.remove("hidden");
    const isSpace = info.scope?.kind === "space";
    $("smart-banner-text").textContent = isSpace
      ? "识别为 UP 主空间 · 可浏览合集/系列或按关键词检索投稿"
      : "识别为合集 / 系列 / 收藏夹范围链接";
    const act = $("smart-banner-action");
    act.textContent = isSpace ? "查看合集与投稿 →" : "提取清单 →";
    act.onclick = () => onOpenScope?.(info);
    return;
  }
  if (info?.kind === "batch") {
    banner.classList.remove("hidden");
    const dirNote = info.subdir ? `（自动归档目录：${info.subdir}）` : "";
    $("smart-banner-text").textContent = `识别到 ${info.count} 条链接或 BV 号${dirNote}`;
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

export function renderScopePreview() {
  const s = store.scopeCache;
  $("scope-result").classList.toggle("hidden", !s);
  if (!s) return;
  $("scope-stats").textContent = `${s.title || "视频清单"} · 有效 ${s.valid_count} 条${s.invalid_count ? ` · 失效 ${s.invalid_count} 条` : ""}`;
  $("scope-content").textContent = s.manifest || "";
}

export function showUnlockDialog(err) {
  const dlg = $("unlock-dialog");
  $("unlock-desc").textContent = err.extra?.requires_password
    ? "当前服务已启用访问口令保护，请输入口令继续。"
    : "本机会话已失效，请从终端打印的带令牌链接重新打开页面。";
  $("unlock-form").classList.toggle("hidden", !err.extra?.requires_password);
  if (!dlg.open) dlg.showModal();
}
