// Single-source-of-truth reactive store and shared DOM/formatting helpers.

export const $ = (id) => document.getElementById(id);

export const QUALITY_LABELS = {
  best: "最高可用",
  "4k": "4K 及以下",
  "1080p": "1080P 及以下",
  "720p": "720P 及以下",
};

export const CONFLICT_LABELS = {
  skip: "跳过已有",
  overwrite: "覆盖已有",
  rename: "自动重命名",
};

export const store = {
  app: null,
  stageLabels: {},
  quickMode: "video",
  themeChoice: "system",
  auth: null,
  resolved: null,
  resolvedTarget: "",
  resolvedInput: "",
  parts: new Set(),
  smartInfo: null,
  searchState: null,
  searchPrev: null,
  digestCache: null,
  scopeCache: null,
  queue: { max_workers: 1, running: [], queued: [], history: [] },
  queueExpanded: false,
  dockDismissedId: "",
  qr: { status: "idle" },
  sse: null,
  sseConnected: false,
  sseDisconnectedNotified: false,
  shuttingDown: false,
  resolveTimer: null,
};

const listeners = new Set();

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function setState(patch) {
  const changedKeys = new Set(Object.keys(patch));
  Object.assign(store, patch);
  for (const listener of listeners) {
    listener(changedKeys);
  }
}

export function el(tag, props = {}, ...children) {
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

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

export function toast(msg, isErr = false) {
  const node = el("div", { class: `toast${isErr ? " is-err" : ""}` }, msg);
  $("toast-region").appendChild(node);
  setTimeout(() => node.remove(), 3500);
}

export async function copyText(text, okMsg = "已复制到剪贴板") {
  try {
    await navigator.clipboard.writeText(text);
    toast(okMsg);
  } catch {
    toast("浏览器拒绝自动复制，请手动全选复制。", true);
  }
}

export function fmtDur(sec) {
  if (typeof sec !== "number" || sec < 0) return "";
  const t = Math.round(sec);
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = t % 60;
  const p = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}

export function fmtCount(n) {
  if (typeof n !== "number") return "-";
  return n >= 1e8 ? `${(n / 1e8).toFixed(2)}亿` : n >= 1e4 ? `${(n / 1e4).toFixed(1)}万` : String(n);
}

export function fmtSpeed(bytesPerSec) {
  if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return "";
  if (bytesPerSec >= 1024 * 1024) return `${(bytesPerSec / (1024 * 1024)).toFixed(1)} MB/s`;
  return `${Math.max(1, Math.round(bytesPerSec / 1024))} KB/s`;
}

export function isSafeCover(url) {
  try {
    const u = new URL(url);
    return (
      u.protocol === "https:" &&
      (u.hostname === "hdslb.com" ||
        u.hostname.endsWith(".hdslb.com") ||
        u.hostname === "biliimg.com" ||
        u.hostname.endsWith(".biliimg.com"))
    );
  } catch {
    return false;
  }
}

export function getPrefs() {
  const quality = $("pref-quality").value;
  const conflict = $("pref-conflict").value;
  const allowCustom = Boolean(store.app?.mode?.allow_custom_paths);
  const output_dir = allowCustom ? ($("pref-output-dir").value.trim() || undefined) : undefined;
  const audio_dir = allowCustom ? ($("pref-audio-dir")?.value.trim() || undefined) : undefined;
  const doc_dir = allowCustom ? ($("pref-doc-dir")?.value.trim() || undefined) : undefined;
  return { quality, conflict, output_dir, audio_dir, doc_dir };
}

export function partsSpec() {
  const pages = store.resolved?.video?.pages || [];
  if (pages.length <= 1 || store.parts.size === 0) return undefined;
  if (store.parts.size === pages.length) return "all";
  return Array.from(store.parts).sort((a, b) => a - b).join(",");
}
