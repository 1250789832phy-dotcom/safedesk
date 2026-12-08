import { createMaterials } from "./materials.js";
import { createAgentViews } from "./agent.js";

export async function request(path, { method = "GET", data, signal, headers = {} } = {}) {
  const upload = data instanceof FormData;
  const response = await fetch(path, {
    method, signal,
    headers: {
      ...(method !== "GET" && (upload ? { "X-Studio-Upload": "1" } : { "Content-Type": "application/json" })),
      ...(path.startsWith("/settings/") && method !== "GET" && { "X-SafeDesk-Settings": "1" }),
      ...headers,
    },
    body: method === "GET" ? undefined : upload ? data : JSON.stringify(data ?? {}),
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) {
    const detail = result?.detail;
    throw new Error(typeof detail === "string" ? detail : detail?.message ||
      (Array.isArray(detail) ? "请检查输入格式。" : `请求未完成（HTTP ${response.status}）。`));
  }
  return result;
}

const paths = {
  library: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  archive: "M4 8h16v12H4z M3 4h18v4H3z M10 12h4",
  tasks: "M8 5H5v15h14V5h-3 M8 3h8v4H8z M8 13l2 2 5-5",
  settings: "M4 7h16 M4 17h16 M9 4v6 M15 14v6",
  search: "M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0z M15 15l5 5",
  plus: "M12 5v14 M5 12h14",
  upload: "M12 16V4 M7 9l5-5 5 5 M4 16v4h16v-4",
  media: "M4 5h16v14H4z M4 16l5-5 4 4 3-3 4 4",
  refresh: "M20 7v5h-5 M4 17v-5h5 M5 9a7 7 0 0 1 12-3l3 6 M4 12l3 6a7 7 0 0 0 12-3",
};
const sections = [
  ["library", "素材", "素材库", "浏览镜头素材，把选中的图片或视频放到当前画布。"],
  ["archive", "归档", "素材归档", "按项目、剧集和镜头整理本机图片与视频。"],
  ["tasks", "任务", "任务与验收", "查看执行计划、工具记录和独立验收结果。"],
  ["settings", "配置", "工作区配置", "管理素材存储位置和 SafeDesk 模型。"],
];

export function createWorkspace(React, insertCommand) {
  const h = React.createElement;
  const { useState, useEffect, useRef } = React;
  const Icon = ({ name, size = 16 }) => h("svg", { width: size, height: size, viewBox: "0 0 24 24",
    fill: "none", stroke: "currentColor", strokeWidth: 1.65, strokeLinecap: "round", strokeLinejoin: "round",
    "aria-hidden": true }, h("path", { d: paths[name] }));
  const Button = ({ children, tone = "", icon, type = "button", ...props }) =>
    h("button", { ...props, type, className: `digi-button ${tone}` }, icon && h(Icon, { name: icon }), children);
  const Field = ({ label, children }) => h("label", { className: "digi-field" }, h("span", null, label), children);
  const Status = ({ state }) => state.text && h("p", { role: state.error ? "alert" : "status",
    className: `digi-status ${state.error ? "is-error" : ""}` }, state.text);
  const Empty = ({ icon = "media", title, text, children }) => h("div", { className: "digi-empty" },
    h("span", { className: "digi-empty-icon" }, h(Icon, { name: icon, size: 21 })),
    h("strong", null, title), text && h("p", null, text), children);
  const Card = ({ title, children, open = false }) => h("details", { className: "digi-card", open: open || undefined },
    h("summary", null, title), h("div", { className: "digi-card-body" }, children));
  function useAction() {
    const [state, setState] = useState({ busy: false, text: "" });
    const pending = useRef(false);
    const set = (text, error = false) => setState({ busy: pending.current, text, error });
    const run = async (text, work) => {
      if (pending.current) return;
      pending.current = true;
      set(text);
      try {
        const result = await work();
        pending.current = false;
        set(result || "");
      } catch (error) {
        pending.current = false;
        set(error.message, true);
      }
    };
    return { ...state, set, run };
  }
  function useRead(path, version = 0, delay = 0) {
    const [state, setState] = useState({});
    useEffect(() => {
      if (!path) return;
      const controller = new AbortController();
      setState((previous) => ({ ...previous, path, error: "", loading: true }));
      const timer = setTimeout(() => {
        request(path, { signal: controller.signal }).then(
          data => { if (!controller.signal.aborted) setState({ path, data }); },
          error => { if (!controller.signal.aborted) setState({ path, error: error.message }); },
        );
      }, delay);
      return () => { clearTimeout(timer); controller.abort(); };
    }, [path, version, delay]);
    return path && state.path === path ? state : { loading: Boolean(path) };
  }
  const kits = { h, React, Button, Field, Status, Empty, Card, Icon, request, useAction, useRead };
  const { Library, Archive, Storage } = createMaterials(kits, insertCommand);
  const { Tasks, Models } = createAgentViews(kits);
  return function Workspace({ ctx, view }) {
    const [section, setSection] = useState("library");
    const [visited, setVisited] = useState(["library"]);
    const [version, setVersion] = useState(0);
    const refresh = () => setVersion(value => value + 1);
    useEffect(() => {
      const update = () => setVersion(value => value + 1);
      window.addEventListener("digi-materials-changed", update);
      return () => window.removeEventListener("digi-materials-changed", update);
    }, []);
    const select = id => { setSection(id); setVisited(previous => previous.includes(id) ? previous : [...previous, id]); };
    const state = useRead("/studio/library", version);
    const library = state.data;
    const items = useRead(library?.status === "ready" ? "/studio/items" : null, version);
    const shared = { ctx, view, library, items: items.data || [], version, refresh, select };
    const [, , title, description] = sections.find(([id]) => id === section);
    return h("div", { className: "digi-workspace", "aria-label": "DI-GI 画布工作区", "data-canvas-no-zoom": true },
      h("link", { rel: "stylesheet", href: "/di-gi/ui/workspace.css" }),
      h("nav", { className: "digi-nav", "aria-label": "工作区视图" },
        sections.map(([id, label]) => h("button", { key: id, type: "button",
          "aria-current": id === section ? "page" : undefined, onClick: () => select(id) },
        h(Icon, { name: id }), label))),
      h("div", { className: "digi-scroll" },
        h("header", { className: "digi-header" },
          h("div", { className: "digi-header-row" }, h("h2", null, title),
            section === "library" && library?.status === "ready" &&
              h(Button, { tone: "primary", icon: "plus", onClick: () => select("archive") }, "导入")),
          section !== "library" && h("p", null, description)),
        (state.error || items.error) && (section === "library" || section === "archive") && h("div", { className: "digi-stack" },
          h(Status, { state: { text: state.error || items.error, error: true } }), h(Button, { onClick: refresh }, "重试")),
        visited.map(id => h("div", { key: id, hidden: id !== section },
          id === "library" ? h(Library, shared) : id === "archive" ? h(Archive, shared) :
          id === "tasks" ? h(Tasks) : h("div", { className: "digi-stack" }, h(Storage, shared), h(Models))))));
  };
}

const mediaExtensions = { "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif", "image/bmp": ".bmp", "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm" };
const extensionTypes = Object.fromEntries(Object.entries(mediaExtensions).map(([type, extension]) => [extension, type]));
extensionTypes[".jpeg"] = "image/jpeg";
const mediaType = name => extensionTypes[name.toLowerCase().match(/\.[^.]+$/)?.[0]];
const stages = { reference: "参考素材", image: "生成底图", upscale: "二采放大", video: "生成视频" };

export async function selectedMediaFiles(selected, resolve, readImage, readVideo) {
  if (!selected.length || selected.length > 64) throw new Error("请选择 1–64 张图片或视频。");
  const files = [];
  let bytes = 0;
  for (const node of selected) {
    const media = resolve(node);
    if (!media || !["image", "video"].includes(media.kind)) throw new Error(`「${node.title || "未命名节点"}」还没有可归档的图片或视频。`);
    if (!media.storageKey) {
      const url = new URL(media.url, location.origin);
      if (url.origin !== location.origin && !["blob:", "data:"].includes(url.protocol))
        throw new Error("外部链接素材请先下载或导入到画布，再进行归档。");
    }
    const blob = await (media.kind === "image" ? readImage : readVideo)(media.storageKey, media.url);
    const type = mediaExtensions[blob.type] ? blob.type : mediaType(node.title || "");
    if (!type || !type.startsWith(media.kind + "/") || !blob.size) throw new Error("素材没有可识别的图片或视频格式。");
    bytes += blob.size;
    if (bytes > 512 * 1024 ** 2) throw new Error("本批素材超过 512 MB，请拆分归档。");
    const base = (node.title || "画布素材").replace(/[\\/:*?\"<>|\x00-\x1f]/g, "_").slice(0, 120);
    const name = mediaType(base) === type ? base : base.replace(/\.[a-zA-Z0-9]{1,5}$/, "") + mediaExtensions[type];
    files.push(new File([blob], name, { type }));
  }
  return files;
}

export function createProductionAssistant(React) {
  const h = React.createElement;
  const { useState, useEffect, useRef } = React;
  return function ProductionAssistant({ selected, resolve, readImage, readVideo, insert }) {
    const [open, setOpen] = useState(true);
    const [mode, setMode] = useState("archive");
    const [instruction, setInstruction] = useState("");
    const [project, setProject] = useState("");
    const [stage, setStage] = useState("image");
    const [projects, setProjects] = useState([]);
    const [ready, setReady] = useState(false);
    const [plan, setPlan] = useState(null);
    const [results, setResults] = useState(null);
    const [status, setStatus] = useState("");
    const [error, setError] = useState(false);
    const [busy, setBusy] = useState(false);
    const pending = useRef(false);
    const [receipt, setReceipt] = useState(null);
    const [history, setHistory] = useState([]);
    const [reviewAction, setReviewAction] = useState(null);
    const refresh = async () => {
      const library = await request("/studio/library");
      setReady(library.status === "ready");
      if (library.status === "ready") {
        const [items, records] = await Promise.all([request("/studio/items"), request("/studio/archive/history")]);
        setProjects(items.filter(item => item.kind === "project")); setHistory(records);
      } else { setProjects([]); setHistory([]); }
    };
    useEffect(() => {
      const update = () => refresh().catch(() => setReady(false));
      update(); window.addEventListener("digi-materials-changed", update);
      return () => window.removeEventListener("digi-materials-changed", update);
    }, []);
    const run = async (label, operation) => {
      if (pending.current) return;
      pending.current = true; setBusy(true); setError(false); setStatus(label);
      try { setStatus(await operation()); }
      catch (err) { setError(true); setStatus(err.message); }
      finally { pending.current = false; setBusy(false); }
    };
    const submit = event => {
      event.preventDefault(); setPlan(null); setResults(null);
      if (mode === "search") return run("正在检索素材…", async () => {
        const params = new URLSearchParams({ q: instruction.trim() });
        if (project) params.set("project_id", project);
        const rows = await request(`/studio/assets?${params}`);
        setResults(rows); return `找到 ${rows.length} 项素材。`;
      });
      return run("正在读取画布选中素材并规划归档…", async () => {
        const files = await selectedMediaFiles(selected, resolve, readImage, readVideo);
        const result = await request("/studio/archive/preview", { method: "POST", data: {
          instruction: instruction.trim(), project_id: project || null, stage, files: files.map(file => ({ name: file.name, size: file.size })),
        } });
        setPlan({ ...result, sourceFiles: files }); return "归档清单已生成。确认后才会复制文件。";
      });
    };
    const confirm = () => run("正在归档并独立校验文件…", async () => {
      const data = new FormData(); data.set("plan_id", plan.id);
      plan.sourceFiles.forEach(file => data.append("files", file, file.name));
      const outcome = await request("/studio/archive/confirm", { method: "POST", data });
      setReceipt({ plan: plan.id, count: outcome.assets.length, folder: plan.folder });
      setPlan(null); window.dispatchEvent(new Event("digi-materials-changed"));
      return `已归档 ${outcome.assets.length} 项。文件内容与索引验收通过。`;
    });
    const reuse = asset => run("正在加入画布…", async () => {
      const type = mediaType(asset.filename), kind = type?.startsWith("video/") ? "video" : "image";
      await insert({ kind, title: asset.filename, mimeType: type, url: new URL(`/studio/assets/${encodeURIComponent(asset.id)}/content`, location.origin).href,
        width: 768, height: kind === "video" ? 432 : 768, bytes: asset.size_bytes });
      return `已加入画布：${asset.filename}`;
    });
    const changeArchive = () => run("正在校验并更新整批归档…", async () => {
      const { id, state } = reviewAction;
      const action = state === "archived" ? "undo" : "restore";
      await request(`/studio/archive/${encodeURIComponent(id)}/${action}`, { method: "POST" });
      setReviewAction(null); setReceipt(null); setResults(null);
      await refresh(); window.dispatchEvent(new Event("digi-materials-changed"));
      return action === "undo" ? "已撤销归档，文件保留在可恢复目录。" : "已恢复归档及索引。";
    });
    const btn = (label, props = {}) => h("button", { type: "button", className: "digi-button", ...props }, label);
    const reset = () => { setPlan(null); setResults(null); setStatus(""); setError(false); };
    return h("aside", { className: `digi-workspace digi-assistant ${open ? "" : "digi-assistant-collapsed"}`, "aria-label": "DI-GI 制作助手", "data-canvas-no-zoom": true },
      h("link", { rel: "stylesheet", href: "/di-gi/ui/workspace.css" }),
      h("div", { className: "digi-assistant-head" }, open && h("div", null, h("strong", null, "制作助手"), h("small", null, "归档 · 检索 · 验收")), btn(open ? "收起" : "助手", { onClick: () => setOpen(!open), title: open ? "收起制作助手" : "打开制作助手" })),
      open && h("div", { className: "digi-scroll digi-stack" },
        h("div", { className: "digi-assistant-tabs" }, btn("对话归档", { "aria-pressed": mode === "archive", disabled: busy, onClick: () => { setMode("archive"); reset(); } }), btn("检索素材", { "aria-pressed": mode === "search", disabled: busy, onClick: () => { setMode("search"); reset(); } })),
        !ready && h("p", { className: "digi-status" }, "请先在左侧配置素材库。"),
        mode === "archive" && h("section", { className: "digi-selection" }, h("strong", null, `画布已选 · ${selected.length} 项`),
          selected.length ? h("ul", null, selected.map(node => h("li", { key: node.id }, node.title || "未命名节点"))) : h("p", null, "在画布中选中已生成或导入的素材，再输入归档指令。")),
        h("form", { className: "digi-stack", onSubmit: submit },
          h("label", { className: "digi-field" }, "所属项目", h("select", { value: project, disabled: busy, onChange: e => { setProject(e.target.value); reset(); } }, h("option", { value: "" }, "全部 / 自动匹配"), projects.map(p => h("option", { key: p.id, value: p.id }, p.title)))),
          mode === "archive" && h("label", { className: "digi-field" }, "素材阶段", h("select", { value: stage, disabled: busy, onChange: e => { setStage(e.target.value); reset(); } }, Object.entries(stages).map(([value, name]) => h("option", { key: value, value }, name)))),
          h("textarea", { "aria-label": "制作助手指令", value: instruction, disabled: busy, required: true, rows: 3, maxLength: mode === "search" ? 200 : 240, onChange: e => { setInstruction(e.target.value); reset(); }, placeholder: mode === "archive" ? "把这些素材归到第一集第一个镜头，二采放大" : "输入文件名、镜头名或素材描述" }),
          btn(mode === "archive" ? "生成归档计划" : "检索", { type: "submit", className: "digi-button primary", disabled: busy || !ready || !instruction.trim() || (mode === "archive" && !selected.length) })),
        plan && h("section", { className: "digi-review" }, h("strong", null, "归档计划 · 待确认"), h("span", null, `${plan.project} / 第 ${plan.episode_number} 集 / 镜头 ${plan.shot_number}`), h("small", null, `${stages[plan.stage]} · ${plan.files.length} 项`), h("small", { className: "digi-break" }, plan.folder), h("ul", { className: "digi-manifest" }, plan.files.map((file, i) => h("li", { key: i }, file.name))), btn("确认归档", { disabled: busy, className: "digi-button primary", onClick: confirm })),
        status && h("p", { className: `digi-status ${error ? "is-error" : ""}`, role: error ? "alert" : "status" }, status),
        receipt && h("section", { className: "digi-review" }, h("strong", null, "最近一次归档验收"), h("small", null, `${receipt.count} 项 · 写入与索引校验通过`), h("small", { className: "digi-break" }, receipt.folder)),
        h("details", { className: "digi-card" }, h("summary", null, `归档记录 · ${history.length}`), h("div", { className: "digi-card-body" }, history.length ? history.map(record => h("div", { className: "digi-review digi-archive-record", key: record.id },
          h("strong", null, `${record.assets.length} 项 · ${record.state === "archived" ? "已验收" : "已撤销"}`),
          h("small", null, new Date(record.created_at).toLocaleString()),
          h("small", { className: "digi-break" }, record.assets.map(a => a.filename).join("、")),
          btn(record.state === "archived" ? "撤销归档" : "恢复归档", { disabled: busy, onClick: () => setReviewAction(record) }))) : h("small", null, "暂无归档记录。"),
          reviewAction && h("div", { className: "digi-review" }, h("strong", null, reviewAction.state === "archived" ? "确认撤销整批归档？" : "确认恢复整批归档？"), h("small", null, `${reviewAction.assets.length} 个文件 · 校验后操作，保留可恢复副本`), h("div", { className: "digi-actions" }, btn("确认", { disabled: busy, onClick: changeArchive }), btn("取消", { disabled: busy, onClick: () => setReviewAction(null) }))))),
        results && h("div", { className: "digi-asset-grid" }, results.map(asset => h("article", { className: "digi-asset", key: asset.id }, h("div", { className: "digi-thumb" }, asset.available && (mediaType(asset.filename)?.startsWith("video/") ? h("video", { src: `/studio/assets/${asset.id}/content`, controls: true, preload: "metadata" }) : h("img", { src: `/studio/assets/${asset.id}/content`, alt: "" }))), h("div", { className: "digi-asset-info" }, h("strong", { title: asset.filename }, asset.filename), btn("加入画布", { disabled: busy || !asset.available, onClick: () => reuse(asset) })))))));
  };
}
