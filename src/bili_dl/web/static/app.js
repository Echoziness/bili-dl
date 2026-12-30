// Product-first Web UI bootstrap & DOM event binding (zero-build ES Module entry).

import {
  bootstrap,
  cancelQrLogin,
  cancelTask,
  clearTaskHistory,
  closeSearchStage,
  fetchScopeManifest,
  handleSmartInput,
  onApiErr,
  openCollectionInBatch,
  persistPrefs,
  pickDir,
  refreshAuth,
  resetStage,
  resolveVideo,
  restorePrevSearch,
  revealPath,
  runBatch,
  runDigestPreview,
  runSearch,
  runSingle,
  saveDigest,
  saveScopeManifest,
  submitOmni,
} from "./actions.js";
import { postJson } from "./api.js";
import { $, copyText, setState, store, subscribe, toast } from "./store.js";
import {
  renderAppConfig,
  renderAuth,
  renderDigestDrawer,
  renderDock,
  renderQr,
  renderQuickMode,
  renderScopePreview,
  renderSearchStage,
  renderSmartBanner,
  renderStage,
  renderVideoCard,
} from "./views.js";

// ── Theme (System / Light / Dark) ─────────────────────────────────

function applyTheme(choice) {
  setState({ themeChoice: choice });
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
    if (store.themeChoice === "system") applyTheme("system");
  });
}

// ── Store -> View Subscription ────────────────────────────────────

function mountRenderer() {
  const dockActions = {
    onCancelTask: cancelTask,
    onRevealPath: revealPath,
    onClearHistory: clearTaskHistory,
  };
  const qrActions = { onCancelQr: cancelQrLogin };

  const searchActions = {
    onPickVideo: (item) => {
      $("omni-input").value = item.bvid;
      resolveVideo(item.bvid);
    },
    onPickUser: (item) => {
      runSearch({
        scope: item.collections_url,
        type: "collection",
        max_items: 20,
        pushPrev: true,
      });
    },
    onPickCollection: (item) => openCollectionInBatch(item.canonical_url),
    onSwitchTab: (nextType) => {
      const st = store.searchState;
      if (!st || st.result_kind === nextType) return;
      const isSpace = st.scope?.kind === "space";
      const scope = isSpace ? (st.scope.canonical_url || st.reqScope) : undefined;
      runSearch({
        scope,
        keyword: isSpace ? ($("search-space-keyword")?.value.trim() || "") : st.reqKeyword,
        type: nextType,
        sort: "default",
        max_items: 20,
      });
    },
  };
  const smartActions = {
    onRunSearch: (kw) => runSearch({ keyword: kw, type: "video" }),
    onOpenScope: (info) => {
      if (info.scope?.kind === "space") {
        runSearch({
          scope: info.target,
          type: info.scope.default_type || "collection",
          max_items: 20,
        });
      } else {
        openCollectionInBatch(info.target);
      }
    },
  };

  subscribe((changed) => {
    if (changed.has("app")) renderAppConfig();
    if (changed.has("auth")) renderAuth();
    if (changed.has("quickMode")) renderQuickMode();
    if (changed.has("smartInfo")) renderSmartBanner(smartActions);
    if (changed.has("resolved") || changed.has("digestCache") || changed.has("searchState")) renderStage();
    if (changed.has("searchState") || changed.has("searchPrev") || changed.has("resolved")) {
      renderSearchStage(searchActions);
    }
    if (changed.has("resolved") || changed.has("parts")) renderVideoCard();
    if (changed.has("digestCache")) renderDigestDrawer();
    if (changed.has("scopeCache")) renderScopePreview();
    if (
      changed.has("queue") ||
      changed.has("queueExpanded") ||
      changed.has("dockDismissedId") ||
      changed.has("app")
    ) {
      renderDock(dockActions);
    }
    if (changed.has("qr")) renderQr(qrActions);
  });
}

// ── Event Binding ─────────────────────────────────────────────────

function bind() {
  $("brand-reset").addEventListener("click", () => {
    $("omni-input").value = "";
    resetStage();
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
    dlg.addEventListener("click", (e) => {
      if (e.target === dlg && dlg.id !== "unlock-dialog") dlg.close();
    });
  });

  // Omni input: auto-detect on paste, smart go on click/Enter
  const input = $("omni-input");
  input.addEventListener("paste", () => {
    setTimeout(() => handleSmartInput(input.value, { autoResolve: true }), 10);
  });
  input.addEventListener("input", () => {
    clearTimeout(store.resolveTimer);
    $("clear-input-btn").classList.toggle("hidden", !input.value.trim());
    store.resolveTimer = setTimeout(() => {
      handleSmartInput(input.value, { autoResolve: false });
    }, 120);
  });
  $("go-btn").addEventListener("click", () => submitOmni(input.value));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitOmni(input.value);
  });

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
    resetStage();
    input.focus();
  });

  // Hero quick-mode pills
  $("quick-mode-pills").addEventListener("click", (e) => {
    const p = e.target.closest(".q-pill");
    if (p) setState({ quickMode: p.dataset.quick });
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
    if (store.digestCache?.content) copyText(store.digestCache.content, "已复制完整视频文稿，可直接粘贴给 AI");
  });
  $("digest-save-btn").addEventListener("click", saveDigest);

  $("btn-run-comments").addEventListener("click", () => {
    const extra = { sort: $("comment-sort").value, with_replies: $("comment-replies").checked };
    const lim = $("comment-limit").value.trim();
    if (lim) extra.limit = Number(lim);
    $("comments-dialog").close();
    runSingle("comments", extra);
  });

  // Search stage controls
  $("search-back-btn")?.addEventListener("click", restorePrevSearch);
  $("search-close-btn")?.addEventListener("click", closeSearchStage);
  $("search-sort")?.addEventListener("change", () => {
    const st = store.searchState;
    if (!st) return;
    runSearch({
      scope: st.reqScope || undefined,
      keyword: st.scope?.kind === "space" ? ($("search-space-keyword")?.value.trim() || "") : st.reqKeyword,
      type: st.result_kind,
      sort: $("search-sort").value,
      max_items: 20,
    });
  });
  const runSpaceFilter = () => {
    const st = store.searchState;
    if (!st || st.scope?.kind !== "space") return;
    runSearch({
      scope: st.reqScope || st.scope.canonical_url,
      keyword: $("search-space-keyword").value.trim(),
      type: st.result_kind,
      sort: st.result_kind === "collection" ? "default" : ($("search-sort").value || "default"),
      max_items: 20,
    });
  };
  $("search-space-go")?.addEventListener("click", runSpaceFilter);
  $("search-space-keyword")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") runSpaceFilter();
  });

  // Batch & scope manifest dialog
  $("scope-fetch-btn").addEventListener("click", fetchScopeManifest);
  $("scope-keyword")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") fetchScopeManifest();
  });
  $("scope-fill-btn").addEventListener("click", () => {
    if (!store.scopeCache?.manifest) return;
    $("batch-text").value = store.scopeCache.manifest;
    toast("已填入批量队列，可按需删减条目");
  });
  $("scope-save-btn").addEventListener("click", saveScopeManifest);
  $("batch-run-btn").addEventListener("click", runBatch);
  $("batch-clear-btn").addEventListener("click", () => { $("batch-text").value = ""; });

  // Settings & theme
  $("pref-quality").addEventListener("change", () => persistPrefs());
  $("pref-conflict").addEventListener("change", () => persistPrefs());
  $("pref-output-dir").addEventListener("change", () => persistPrefs());
  $("pref-audio-dir")?.addEventListener("change", () => persistPrefs());
  $("pref-doc-dir")?.addEventListener("change", () => persistPrefs());
  document.querySelectorAll("[data-pick-dir]").forEach((btn) => {
    btn.addEventListener("click", () => pickDir(btn.dataset.pickDir));
  });
  const openDirMeta = {
    output: ["pref-output-dir", "output_dir"],
    audio: ["pref-audio-dir", "audio_dir"],
    doc: ["pref-doc-dir", "doc_dir"],
  };
  document.querySelectorAll("[data-open-dir]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const [inputId, cfgKey] = openDirMeta[btn.dataset.openDir] || openDirMeta.output;
      const dir = $(inputId)?.value.trim() || store.app?.config?.[cfgKey] || "";
      revealPath(dir);
    });
  });
  $("theme-seg").addEventListener("click", (e) => {
    const b = e.target.closest("[data-theme-choice]");
    if (b) applyTheme(b.dataset.themeChoice);
  });

  // Account & shutdown
  $("auth-refresh-btn").addEventListener("click", () => refreshAuth().then(() => toast("已刷新")).catch(onApiErr));
  $("qr-start-btn").addEventListener("click", () => postJson("/api/auth/qr/start").catch(onApiErr));
  $("auth-logout-btn").addEventListener("click", () => {
    postJson("/api/auth/logout")
      .then(() => {
        toast("已退出登录");
        return refreshAuth();
      })
      .catch(onApiErr);
  });
  $("shutdown-btn").addEventListener("click", () => {
    setState({ shuttingDown: true });
    postJson("/api/shutdown")
      .then(() => {
        $("settings-dialog").close();
        toast("服务已关闭，可关闭此标签页");
        store.sse?.close();
      })
      .catch((err) => {
        setState({ shuttingDown: false });
        onApiErr(err);
      });
  });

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

mountRenderer();
initTheme();
bind();
bootstrap();
