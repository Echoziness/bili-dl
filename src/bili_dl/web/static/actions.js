// Business actions, Core API calls, and SSE event orchestration.

import { ApiError, connectEvents, getJson, postJson } from "./api.js";
import { $, getPrefs, partsSpec, setState, store, toast } from "./store.js";
import { renderPrefSummary, showUnlockDialog } from "./views.js";

let classifySeq = 0;

export function onApiErr(err) {
  if (err instanceof ApiError && err.status === 401 && err.code === "UNAUTHORIZED") {
    showUnlockDialog(err);
    return;
  }
  toast(err?.message || "操作失败", true);
}

export async function refreshAuth() {
  const { auth } = await getJson("/api/auth/status");
  setState({ auth });
}

export async function classifyRemote(raw) {
  const trimmed = raw.trim();
  if (!trimmed) return { kind: "empty", target: "", count: 0, text: "" };
  return postJson("/api/classify", { text: trimmed });
}

export function resetStage() {
  setState({
    resolved: null,
    resolvedTarget: "",
    resolvedInput: "",
    parts: new Set(),
    smartInfo: null,
    searchState: null,
    searchPrev: null,
    digestCache: null,
  });
}

export async function runSearch({
  scope = undefined,
  keyword = "",
  type = undefined,
  sort = "default",
  max_items = 20,
  pushPrev = false,
} = {}) {
  const goBtn = $("go-btn");
  goBtn.disabled = true;
  goBtn.textContent = "…";
  const prev = pushPrev ? store.searchState : store.searchPrev;
  try {
    const res = await postJson("/api/search", {
      scope,
      keyword,
      type,
      sort,
      max_items,
    });
    if (res.search) {
      setState({
        resolved: null,
        resolvedTarget: "",
        resolvedInput: "",
        digestCache: null,
        smartInfo: null,
        searchPrev: scope ? prev : null,
        searchState: {
          ...res.search,
          reqScope: scope || "",
          reqKeyword: keyword,
          reqType: res.search.result_kind,
          reqSort: sort,
        },
      });
    }
  } catch (err) {
    onApiErr(err);
  } finally {
    goBtn.disabled = false;
    goBtn.textContent = "→";
  }
}

export function restorePrevSearch() {
  if (!store.searchPrev) return;
  setState({ searchState: store.searchPrev, searchPrev: null });
}

export function closeSearchStage() {
  setState({ searchState: null, searchPrev: null });
}

export function openCollectionInBatch(canonicalUrl) {
  $("scope-input").value = canonicalUrl;
  if ($("scope-keyword")) $("scope-keyword").value = "";
  if ($("scope-sort")) $("scope-sort").value = "default";
  $("batch-dialog").showModal();
  fetchScopeManifest();
}

export function openBatchWithText(text) {
  $("batch-text").value = text;
  $("batch-dialog").showModal();
}

export async function resolveVideo(target) {
  const clean = target.trim();
  if (!clean) return;
  const goBtn = $("go-btn");
  goBtn.disabled = true;
  goBtn.textContent = "…";
  try {
    const data = await postJson("/api/resolve", { target: clean });
    setState({
      resolved: data,
      resolvedTarget: data.video.url || clean,
      resolvedInput: clean,
      parts: new Set(data.video.selected_parts || [1]),
      digestCache: null,
      smartInfo: null,
      searchState: null,
    });
  } catch (err) {
    onApiErr(err);
  } finally {
    goBtn.disabled = false;
    goBtn.textContent = "→";
  }
}

function normalizeQueue(raw) {
  return {
    max_workers: raw?.max_workers || 1,
    running: Array.isArray(raw?.running) ? raw.running : [],
    queued: Array.isArray(raw?.queued) ? raw.queued : [],
    history: Array.isArray(raw?.history) ? raw.history : [],
  };
}

function upsertById(list, item) {
  const idx = list.findIndex((x) => x.id === item.id);
  if (idx === -1) return [...list, item];
  const next = list.slice();
  next[idx] = item;
  return next;
}

function dirOverridesForAction(action) {
  const { output_dir, audio_dir, doc_dir } = getPrefs();
  if (action === "digest" || action === "comments") {
    return { doc_dir };
  }
  if (action === "media" || action === "all" || action === "audio") {
    return { output_dir, audio_dir };
  }
  return { output_dir };
}

export function runSingle(action, extra = {}) {
  const target = store.resolvedTarget || $("omni-input").value.trim();
  if (!target) return toast("请先粘贴视频链接或 BV 号", true);
  const { quality, conflict } = getPrefs();
  postJson("/api/tasks/run", {
    target,
    action,
    quality,
    conflict,
    parts: partsSpec(),
    ...dirOverridesForAction(action),
    ...extra,
  })
    .then((res) => {
      if (res.queue) {
        const q = normalizeQueue(res.queue);
        setState({ queue: q, dockDismissedId: "" });
        if (q.queued.length > 0) {
          toast(`已加入队列（当前排队 ${q.queued.length} 项）`);
        }
      }
    })
    .catch(onApiErr);
}

export async function runDigestPreview() {
  const target = store.resolvedTarget || $("omni-input").value.trim();
  if (!target) return toast("请先粘贴视频链接或 BV 号", true);
  const { conflict, doc_dir } = getPrefs();
  const btn = $("btn-digest-preview");
  const regenBtn = $("digest-regen-btn");
  const prevLabel = btn.textContent;
  btn.disabled = true;
  regenBtn.disabled = true;
  btn.textContent = "正在生成…";
  try {
    const res = await postJson("/api/digest/preview", {
      target,
      comment_depth: $("digest-depth").value,
      format: $("digest-format").value,
      conflict,
      parts: partsSpec(),
      doc_dir,
    });
    if (res.digest_preview) {
      setState({ digestCache: res.digest_preview });
      $("digest-drawer").scrollIntoView({ behavior: "smooth", block: "nearest" });
      toast("视频文稿已就绪，可直读归档或一键复制给 AI");
    }
  } catch (err) {
    onApiErr(err);
  } finally {
    btn.disabled = false;
    regenBtn.disabled = false;
    btn.textContent = prevLabel;
  }
}

export async function handleSmartInput(raw, { autoResolve = false } = {}) {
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
  setState({ smartInfo: info });
  if (autoResolve && info.kind === "video" && info.target && info.target !== store.resolvedInput) {
    resolveVideo(info.target);
  }
}

export async function submitOmni(raw) {
  clearTimeout(store.resolveTimer);
  let info;
  try {
    info = await classifyRemote(raw);
  } catch (err) {
    return onApiErr(err);
  }
  if (info.kind === "empty") return toast("请先输入关键词或粘贴链接 / BV 号", true);
  if (info.kind === "invalid") return toast("无法识别该链接，请提供 B 站视频或合集/收藏夹/空间链接", true);
  if (info.kind === "query") {
    const type = store.searchState?.reqScope ? "video" : (store.searchState?.reqType || "video");
    return runSearch({ keyword: info.target, type: type === "user" ? "user" : "video" });
  }
  if (info.kind === "scope") {
    if (info.scope?.kind === "space") {
      return runSearch({
        scope: info.target,
        type: info.scope.default_type || "collection",
        max_items: 20,
      });
    }
    return openCollectionInBatch(info.target);
  }
  if (info.kind === "batch") {
    setState({ smartInfo: info });
    return openBatchWithText(info.text);
  }
  const target = info.target || raw.trim();
  if (!store.resolved || store.resolvedInput !== target) {
    resolveVideo(target);
  } else if (store.quickMode === "digest") {
    runDigestPreview();
  } else {
    runSingle("media", { mode: store.quickMode });
  }
}

export async function saveDigest() {
  if (!store.digestCache?.cache_id) return;
  const { conflict, doc_dir } = getPrefs();
  try {
    const r = await postJson("/api/digest/save", {
      cache_id: store.digestCache.cache_id,
      format: $("digest-format").value,
      conflict,
      doc_dir,
    });
    toast(r.task_result?.artifacts?.[0] ? `已保存：${r.task_result.artifacts[0].path}` : "已保存");
  } catch (e) {
    onApiErr(e);
  }
}

export async function fetchScopeManifest() {
  const scope = $("scope-input").value.trim();
  if (!scope) return toast("请输入合集、收藏夹、稍后再看或 UP 主链接", true);
  const keyword = $("scope-keyword")?.value.trim() || "";
  const sort = $("scope-sort")?.value || "default";
  const btn = $("scope-fetch-btn");
  const prevLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "提取中…";
  try {
    const res = await postJson("/api/search", {
      scope,
      keyword,
      type: "video",
      sort,
      max_items: Number($("scope-max").value),
    });
    if (res.search) {
      setState({ scopeCache: res.search });
      toast(`清单提取完成（${res.search.valid_count} 条有效）`);
    }
  } catch (err) {
    onApiErr(err);
  } finally {
    btn.disabled = false;
    btn.textContent = prevLabel;
  }
}

export async function saveScopeManifest() {
  if (!store.scopeCache?.cache_id) return;
  const { conflict, doc_dir } = getPrefs();
  try {
    const r = await postJson("/api/search/save", {
      cache_id: store.scopeCache.cache_id,
      conflict,
      doc_dir,
    });
    toast(r.task_result?.artifacts?.[0] ? `清单已保存：${r.task_result.artifacts[0].path}` : "清单已保存");
  } catch (e) {
    onApiErr(e);
  }
}

export function runBatch() {
  const text = $("batch-text").value;
  if (!text.trim()) return toast("批量队列不能为空", true);
  const [action, mode] = $("batch-action").value.split(":");
  const { quality, conflict } = getPrefs();
  $("batch-dialog").close();
  postJson("/api/tasks/run", {
    action,
    mode,
    text,
    quality,
    conflict,
    ...dirOverridesForAction(action),
  })
    .then((res) => {
      if (res.queue) {
        const q = normalizeQueue(res.queue);
        setState({ queue: q, dockDismissedId: "" });
        const count = res.tasks?.length || 0;
        if (count > 0) toast(`已将 ${count} 项任务加入队列`);
      }
    })
    .catch(onApiErr);
}

export async function persistPrefs(extra = {}) {
  renderPrefSummary();
  if (!store.app?.mode?.loopback_only) return;
  const { quality, conflict, output_dir, audio_dir, doc_dir } = getPrefs();
  try {
    const saved = await postJson("/api/preferences", {
      quality,
      conflict,
      output_dir: output_dir ?? "",
      audio_dir: audio_dir ?? "",
      doc_dir: doc_dir ?? "",
      ...extra,
    });
    if (store.app?.config) {
      const nextApp = {
        ...store.app,
        config: {
          ...store.app.config,
          output_dir: saved.output_dir,
          custom_output_dir: saved.custom_output_dir,
          audio_dir: saved.audio_dir,
          custom_audio_dir: saved.custom_audio_dir,
          doc_dir: saved.doc_dir,
          custom_doc_dir: saved.custom_doc_dir,
        },
      };
      setState({ app: nextApp });
    }
    toast("偏好已保存");
  } catch (err) {
    onApiErr(err);
  }
}

const DIR_PICK_MAP = {
  output: { inputId: "pref-output-dir", configKey: "output_dir", payloadKey: "output_dir", bucket: "video" },
  audio: { inputId: "pref-audio-dir", configKey: "audio_dir", payloadKey: "audio_dir", bucket: "audio" },
  doc: { inputId: "pref-doc-dir", configKey: "doc_dir", payloadKey: "doc_dir", bucket: "doc" },
};

export async function pickDir(kind = "output") {
  const spec = DIR_PICK_MAP[kind] || DIR_PICK_MAP.output;
  try {
    const initial_dir = $(spec.inputId)?.value.trim() || store.app?.config?.[spec.configKey] || "";
    const res = await postJson("/api/desktop/pick-dir", { initial_dir, bucket: spec.bucket });
    if (res.path) {
      if ($(spec.inputId)) $(spec.inputId).value = res.path;
      await persistPrefs({ [spec.payloadKey]: res.path });
    }
  } catch (err) {
    onApiErr(err);
  }
}

export function revealPath(path) {
  if (!path) return;
  postJson("/api/desktop/reveal", { path }).catch(onApiErr);
}

export function cancelTask({ taskId, groupId, all = false } = {}) {
  const payload = {};
  if (taskId) payload.task_id = taskId;
  if (groupId) payload.group_id = groupId;
  if (all) payload.all = true;
  return postJson("/api/tasks/cancel", payload)
    .then((res) => {
      if (res.queue) setState({ queue: normalizeQueue(res.queue) });
      return res;
    })
    .catch((err) => {
      onApiErr(err);
      throw err;
    });
}

export function clearTaskHistory() {
  return postJson("/api/tasks/history/clear")
    .then((res) => {
      if (res.queue) setState({ queue: normalizeQueue(res.queue), dockDismissedId: "" });
    })
    .catch(onApiErr);
}

export function cancelQrLogin() {
  postJson("/api/auth/qr/cancel").catch(onApiErr);
}

async function probeSseFailure() {
  if (store.shuttingDown) return;
  try {
    await getJson("/api/state");
    // Auth is still valid; EventSource is reconnecting transiently.
    if (!store.sseDisconnectedNotified) {
      setState({ sseConnected: false, sseDisconnectedNotified: true });
      toast("实时连接暂时中断，正在自动重连…", true);
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 401 && err.code === "UNAUTHORIZED") {
      store.sse?.close();
      setState({ sse: null, sseConnected: false });
      onApiErr(err);
      return;
    }
    if (!store.sseDisconnectedNotified) {
      setState({ sseConnected: false, sseDisconnectedNotified: true });
      toast("与本地服务断开连接，请确认 bili-dl 服务仍在运行。", true);
    }
  }
}

export function startSse() {
  if (store.sse) store.sse.close();
  const source = connectEvents({
    onOpen: () => {
      const wasDisconnected = store.sseDisconnectedNotified;
      setState({ sseConnected: true, sseDisconnectedNotified: false });
      if (wasDisconnected) toast("已重新连接到本地服务");
    },
    onError: () => {
      probeSseFailure();
    },
    snapshot: (s) => {
      setState({
        queue: normalizeQueue(s.queue),
        qr: s.qr || { status: "idle" },
      });
    },
    queue_changed: (q) => {
      setState({ queue: normalizeQueue(q) });
    },
    task_queued: (t) => {
      const q = store.queue;
      if (q.running.some((x) => x.id === t.id) || q.history.some((x) => x.id === t.id)) return;
      setState({
        queue: { ...q, queued: upsertById(q.queued, t) },
        dockDismissedId: "",
      });
    },
    task_started: (t) => {
      const q = store.queue;
      setState({
        queue: {
          ...q,
          queued: q.queued.filter((x) => x.id !== t.id),
          running: upsertById(q.running, t),
        },
        dockDismissedId: "",
      });
    },
    sdk_event: (evt) => {
      const q = store.queue;
      if (!q.running.length) return;
      const targetId = evt.task_id;
      const idx = targetId
        ? q.running.findIndex((x) => x.id === targetId)
        : 0;
      if (idx === -1) return;
      const next = { ...q.running[idx] };
      if (evt.event === "stage") {
        next.stage = evt.stage;
        next.detail = evt.detail || "";
      } else if (evt.event === "progress") {
        next.progress = evt;
      } else if (evt.event === "warning" && evt.message) {
        toast(`提示：${evt.message}`);
      } else if (evt.event === "artifact" && evt.artifact) {
        next.artifacts = [...(next.artifacts || []), evt.artifact];
      }
      const running = q.running.slice();
      running[idx] = next;
      setState({ queue: { ...q, running } });
    },
    task_finished: (t) => {
      const q = store.queue;
      const nextRunning = q.running.filter((x) => x.id !== t.id);
      const nextQueued = q.queued.filter((x) => x.id !== t.id);
      const nextHistory = [t, ...q.history.filter((x) => x.id !== t.id)].slice(0, 64);
      setState({
        queue: { ...q, running: nextRunning, queued: nextQueued, history: nextHistory },
        dockDismissedId: "",
      });

      const quietRemaining = nextRunning.length > 0 || nextQueued.length > 0;
      if (t.status === "partial") {
        toast(t.error?.message ? `部分完成：${t.error.message}` : "任务部分完成，请检查失败项", true);
      } else if (t.status === "failed") {
        toast(t.error?.message || "任务失败", true);
      } else if (t.status === "cancelled") {
        if (!quietRemaining) toast("任务已取消");
      } else if (!quietRemaining) {
        toast(t.status === "skipped" ? "目标文件已存在，已跳过" : "任务已完成");
      }
    },
    qr_state: (qr) => {
      setState({ qr });
      if (qr.status === "succeeded") {
        toast(qr.message || "登录成功");
        refreshAuth().catch(() => {});
      }
    },
  });
  setState({ sse: source });
}

export async function bootstrap() {
  try {
    const st = await getJson("/api/state");
    if ($("unlock-dialog").open) $("unlock-dialog").close();
    setState({ app: st, stageLabels: st.stage_labels || {}, shuttingDown: false });
    startSse();
    refreshAuth().catch(onApiErr);
  } catch (err) {
    onApiErr(err);
  }
}
