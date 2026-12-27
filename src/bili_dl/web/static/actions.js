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
    hasSubtitles: false,
    smartInfo: null,
    digestCache: null,
  });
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
    });
  } catch (err) {
    onApiErr(err);
  } finally {
    goBtn.disabled = false;
    goBtn.textContent = "→";
  }
}

export function runSingle(action, extra = {}) {
  const target = store.resolvedTarget || $("omni-input").value.trim();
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

export function runDigestPreview() {
  const target = store.resolvedTarget || $("omni-input").value.trim();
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
  if (info.kind === "empty") return toast("请先粘贴视频链接或 BV 号", true);
  if (info.kind === "list" || info.kind === "batch") {
    setState({ smartInfo: info });
    return $("smart-banner-action").click();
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
  const { conflict, output_dir } = getPrefs();
  try {
    const r = await postJson("/api/digest/save", {
      cache_id: store.digestCache.cache_id,
      format: $("digest-format").value,
      conflict,
      output_dir,
    });
    toast(r.task_result?.artifacts?.[0] ? `已保存：${r.task_result.artifacts[0].path}` : "已保存");
  } catch (e) {
    onApiErr(e);
  }
}

export function fetchList() {
  const target = $("list-input").value.trim();
  if (!target) return toast("请输入合集、收藏夹或 UP 主链接", true);
  const { output_dir } = getPrefs();
  postJson("/api/tasks/list", { target, max_items: Number($("list-max").value), output_dir }).catch(onApiErr);
}

export async function saveList() {
  if (!store.listCache?.cache_id) return;
  const { conflict, output_dir } = getPrefs();
  try {
    const r = await postJson("/api/tasks/list/save", {
      cache_id: store.listCache.cache_id,
      conflict,
      output_dir,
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
  const { quality, conflict, output_dir } = getPrefs();
  $("batch-dialog").close();
  postJson("/api/tasks/run", { action, mode, text, quality, conflict, output_dir }).catch(onApiErr);
}

export async function persistPrefs(extra = {}) {
  renderPrefSummary();
  if (!store.app?.mode?.loopback_only) return;
  const { quality, conflict, output_dir } = getPrefs();
  try {
    const saved = await postJson("/api/preferences", {
      quality,
      conflict,
      output_dir: output_dir ?? "",
      ...extra,
    });
    if (store.app?.config) {
      store.app.config.output_dir = saved.output_dir;
      store.app.config.custom_output_dir = saved.custom_output_dir;
    }
    toast("偏好已保存");
  } catch (err) {
    onApiErr(err);
  }
}

export async function pickDir() {
  try {
    const initial_dir = $("pref-output-dir").value.trim() || store.app?.config?.output_dir || "";
    const res = await postJson("/api/desktop/pick-dir", { initial_dir });
    if (res.path) {
      $("pref-output-dir").value = res.path;
      await persistPrefs({ output_dir: res.path });
    }
  } catch (err) {
    onApiErr(err);
  }
}

export function revealPath(path) {
  if (!path) return;
  postJson("/api/desktop/reveal", { path }).catch(onApiErr);
}

export function cancelActiveTask() {
  return postJson("/api/tasks/cancel").catch((err) => {
    onApiErr(err);
    throw err;
  });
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
        activeTask: s.active_task || null,
        qr: s.qr || { status: "idle" },
      });
    },
    task_started: (t) => {
      setState({ activeTask: t, finishedTask: null });
    },
    sdk_event: (evt) => {
      if (!store.activeTask) return;
      const next = { ...store.activeTask };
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
      setState({ activeTask: next });
    },
    task_finished: (t) => {
      const inline = t.status === "succeeded" && Boolean(t.data?.digest_preview || t.data?.list_preview);
      const patch = { activeTask: null, finishedTask: inline ? null : t };
      if (t.status === "succeeded" && t.data?.digest_preview) {
        patch.digestCache = t.data.digest_preview;
      } else if (t.status === "succeeded" && t.data?.list_preview) {
        patch.listCache = t.data.list_preview;
      }
      setState(patch);

      if (t.status === "succeeded" && t.data?.digest_preview) {
        $("digest-drawer").scrollIntoView({ behavior: "smooth", block: "nearest" });
        toast("AI 摘要已就绪，可直接一键复制给 AI");
      } else if (t.status === "succeeded" && t.data?.list_preview) {
        toast(`清单提取完成（${t.data.list_preview.valid_count} 条有效）`);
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
