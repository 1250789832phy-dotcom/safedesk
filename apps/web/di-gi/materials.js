const formats = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp",
  gif: "image/gif", bmp: "image/bmp", mp4: "video/mp4", mov: "video/quicktime", webm: "video/webm" };
const stages = { reference: "参考素材", image: "生成底图", upscale: "二采放大", video: "生成视频" };
const mime = name => formats[name.split(".").pop().toLowerCase()];
const assetURL = asset => `/studio/assets/${encodeURIComponent(asset.id)}/content`;
const limit = 512 * 1024 ** 2;

export function createMaterials(k, insertCommand) {
  const { h, React, Icon, Button, Field, Status, Empty, Card, request, useAction, useRead } = k;
  const { useState, useRef } = React;
  const selectOptions = (list, text, label) => [h("option", { key: "", value: "" }, text),
    ...list.map(item => h("option", { key: item.id, value: item.id }, label ? label(item) : item.title))];
  const projectItems = items => items.filter(item => item.kind === "project");
  function itemLabel(item) {
    return item.path?.split(/[\\/]/).slice(-3).join(" / ") || item.title;
  }
  function Library({ library, items, version, refresh, select, ctx, view }) {
    const [query, setQuery] = useState("");
    const [project, setProject] = useState("");
    const [shot, setShot] = useState("");
    const action = useAction();
    const params = new URLSearchParams();
    if (query.trim()) params.set("q", query.trim());
    if (project) params.set("project_id", project);
    if (shot) params.set("parent_id", shot);
    const assets = useRead(library?.status === "ready" ? `/studio/assets?${params}` : null, version, query.trim() ? 200 : 0);
    const rows = assets.data || [];
    const lookup = new Map(items.map(item => [item.id, item]));
    const shots = items.filter(item => item.kind === "shot" &&
      (!project || lookup.get(item.parent_id)?.parent_id === project));
    if (!library) return h("p", { className: "digi-muted" }, "正在读取素材库…");
    if (library.status !== "ready") return h(Empty, { icon: "library",
      title: library.status === "offline" ? "素材库暂不可用" : "先选一个素材库位置",
      text: library.status === "offline" ? "检查磁盘连接后刷新。" : "本机文件按项目、剧集和镜头存放。" },
      h(Button, { tone: "primary", onClick: library.status === "offline" ? refresh : () => select("settings") },
        library.status === "offline" ? "刷新素材库" : "设置存储位置"));
    function insert(asset, preview) {
      return action.run("正在添加到画布…", async () => {
        const mimeType = mime(asset.filename) || "application/octet-stream";
        const kind = mimeType.startsWith("video/") ? "video" : "image";
        const width = preview?.naturalWidth || preview?.videoWidth || 768;
        const height = preview?.naturalHeight || preview?.videoHeight || (kind === "video" ? 432 : 768);
        await ctx.commands.execute(insertCommand, { asset: { kind, title: asset.filename, mimeType,
          url: new URL(assetURL(asset), location.origin).href, width, height, bytes: asset.size_bytes },
          position: view.getCenter() }, { scope: ctx.scope, signal: ctx.signal });
        return `已添加到当前画布：${asset.filename}`;
      });
    }
    return h("div", { className: "digi-stack digi-library" },
      h("div", { className: "digi-search" }, h(Icon, { name: "search" }), h("input", { type: "search",
        "aria-label": "查找素材", placeholder: "搜索素材、剧集、镜头", maxLength: 200, value: query,
        onChange: event => setQuery(event.target.value) })),
      h("div", { className: "digi-row" },
        h("select", { "aria-label": "筛选项目", value: project, onChange: e => { setProject(e.target.value); setShot(""); } },
          selectOptions(projectItems(items), "全部项目")),
        h("select", { "aria-label": "筛选镜头", value: shot, onChange: e => setShot(e.target.value) },
          selectOptions(shots, "全部镜头", itemLabel))),
      h("div", { className: "digi-listbar" },
        h("span", null, assets.loading ? "正在查找…" : `${rows.filter(row => row.available).length} 项素材${query.trim() ? " · 混合检索" : ""}`),
        h(Button, { icon: "refresh", tone: "icon", onClick: refresh, "aria-label": "刷新素材" })),
      h(Status, { state: action }),
      assets.error && h(Status, { state: { text: assets.error, error: true } }),
      !assets.loading && !assets.error && !rows.length && h(Empty, { title: query ? "没有匹配的素材" : "这个范围还没有素材",
        text: query ? "试试镜头名、文件名或素材类型。" : "选择本机文件或拖入图片和视频。" },
        !query && h(Button, { icon: "plus", onClick: () => select("archive") }, "导入素材")),
      h("div", { className: "digi-asset-grid" }, rows.map(asset => h(Asset, { key: asset.id, asset,
        shot: lookup.get(asset.parent_id)?.title, insert, busy: action.busy }))));
  }
  function Asset({ asset, shot, insert, busy }) {
    const preview = useRef(null);
    const video = mime(asset.filename)?.startsWith("video/");
    return h("article", { className: "digi-asset" },
      h("div", { className: "digi-thumb" },
        !asset.available ? h(Icon, { name: "media", size: 20 }) :
        video ? h("video", { ref: preview, src: assetURL(asset), controls: true, preload: "metadata", "aria-label": asset.filename }) :
        h("img", { ref: preview, src: assetURL(asset), loading: "lazy", alt: "" }),
        h("span", { className: "digi-media-kind" }, video ? "VIDEO" : asset.filename.split(".").pop().toUpperCase())),
      h("div", { className: "digi-asset-info" },
        h("strong", { title: asset.path }, asset.filename),
        h("small", { title: [shot, stages[asset.stage]].filter(Boolean).join(" · ") }, asset.available ? [shot, stages[asset.stage]].filter(Boolean).join(" · ") : "原文件已失联"),
        h(Button, { tone: "text", icon: "plus", title: "加入画布", disabled: busy || !asset.available, onClick: () => insert(asset, preview.current) }, "加入画布")));
  }
  function Storage({ library, refresh }) {
    const [root, setRoot] = useState(null);
    const action = useAction();
    const value = root ?? library?.recommended_root ?? "";
    return h(Card, { title: "素材库位置", open: true },
      h("p", { className: "digi-muted digi-break" }, library?.status === "ready" ? library.root :
        library?.status === "offline" ? `目录暂不可用：${library.root}` : "可在 Windows 窗口中选择磁盘或新建文件夹。"),
      library?.status === "unconfigured" && h("form", { className: "digi-stack", onSubmit: event => {
        event.preventDefault();
        void action.run("正在初始化素材库…", async () => {
          await request("/studio/library", { method: "POST", data: { root: value.trim() } });
          refresh();
          window.dispatchEvent(new Event("digi-materials-changed"));
          return "素材库已就绪。";
        });
      } }, h(Field, { label: "存储路径" }, h("input", { value, required: true, maxLength: 1024,
        disabled: action.busy, onChange: event => setRoot(event.target.value) })),
      h("div", { className: "digi-actions" },
        h(Button, { disabled: action.busy, onClick: () => action.run("请在 Windows 窗口中选择或新建文件夹。", async () => {
          const result = await request("/studio/library/pick-folder", { method: "POST" });
          if (result.root) setRoot(result.root);
          return result.root ? "已选择位置。确认后初始化。" : "已取消选择。";
        }) }, "选择或新建文件夹"),
        h(Button, { type: "submit", tone: "primary", disabled: action.busy }, "使用此目录"))),
      library?.status === "offline" && h(Button, { onClick: refresh }, "刷新目录状态"),
      h(Status, { state: action }));
  }
  function AddLevel({ items, refresh }) {
    const action = useAction();
    const [kind, setKind] = useState("project");
    const [parent, setParent] = useState("");
    const types = { project: ["项目", "projects"], episode: ["剧集", "episodes", "project"], shot: ["镜头", "shots", "episode"] };
    const [label, endpoint, parentKind] = types[kind];
    const parents = items.filter(item => item.kind === parentKind);
    const parentId = parents.some(item => item.id === parent) ? parent : parents.length === 1 ? parents[0].id : "";
    return h(Card, { title: "项目、剧集和镜头" },
      h("form", { className: "digi-stack", onSubmit: event => {
        event.preventDefault();
        const form = event.currentTarget;
        const fields = new FormData(form);
        const title = fields.get("title").trim();
        return action.run(`正在创建${label}…`, async () => {
          await request(`/studio/${endpoint}`, { method: "POST", data: { title,
            ...(parentKind && { parent_id: parentId, number: Number(fields.get("number")) }) } });
          form.elements.title.value = "";
          refresh();
          window.dispatchEvent(new Event("digi-materials-changed"));
          return `已创建${label}：${title}`;
        });
      } },
      h(Field, { label: "创建类型" }, h("select", { value: kind, disabled: action.busy, onChange: e => { setKind(e.target.value); setParent(""); } },
        Object.entries(types).map(([value, entry]) => h("option", { key: value, value }, entry[0])))),
      parentKind && h(Field, { label: "所属目录" }, h("select", { required: true, disabled: action.busy, value: parentId,
        onChange: event => setParent(event.target.value) }, selectOptions(parents, "请选择", itemLabel))),
      h(Field, { label: `${label}名称` }, h("input", { name: "title", required: true, maxLength: 120, disabled: action.busy })),
      parentKind && h(Field, { label: "序号" }, h("input", { name: "number", type: "number", required: true, min: 1,
        max: 999, step: 1, defaultValue: 1, disabled: action.busy })),
      h(Button, { type: "submit", disabled: action.busy || Boolean(parentKind && !parentId) }, `创建${label}`),
      h(Status, { state: action })));
  }
  function Archive({ library, items, refresh, select }) {
    const [files, setFiles] = useState([]);
    const [dragging, setDragging] = useState(false);
    const [stage, setStage] = useState("image");
    const [project, setProject] = useState("");
    const [instruction, setInstruction] = useState("");
    const [plan, setPlan] = useState(null);
    const input = useRef(null);
    const action = useAction();
    if (library?.status !== "ready") return h(Empty, { icon: "archive", title: "素材库还未就绪" },
      h(Button, { onClick: () => select("settings") }, "查看素材库设置"));
    const size = files.reduce((sum, file) => sum + file.size, 0);
    const add = incoming => {
      if (action.busy) return;
      const added = [];
      let bytes = size;
      for (const file of incoming) {
        if (files.length + added.length === 64) break;
        if (!mime(file.name) || !file.size || bytes + file.size > limit) continue;
        added.push(file);
        bytes += file.size;
      }
      if (added.length) { setFiles([...files, ...added]); setPlan(null); }
      action.set(added.length < incoming.length ? `已加入 ${added.length} 个。仅支持图片或视频，每批最多 64 个、合计 512 MB。` : "");
    };
    const preview = event => {
      event.preventDefault();
      setPlan(null);
      void action.run("正在查找目标镜头…", async () => {
        setPlan(await request("/studio/archive/preview", { method: "POST", data: {
          instruction: instruction.trim(), project_id: project || null, stage,
          files: files.map(file => ({ name: file.name, size: file.size })),
        } }));
        return "请核对归档清单。";
      });
    };
    const confirm = () => action.run("正在复制并核对素材…", async () => {
      const data = new FormData();
      data.set("plan_id", plan.id);
      files.forEach(file => data.append("files", file, file.name));
      const result = await request("/studio/archive/confirm", { method: "POST", data });
      setFiles([]);
      setPlan(null);
      refresh();
      window.dispatchEvent(new Event("digi-materials-changed"));
      return `已归档 ${result.assets.length} 个素材。`;
    });
    return h("div", { className: "digi-stack" }, h(AddLevel, { items, refresh }),
      h("form", { className: "digi-stack", onSubmit: preview },
        h("div", { className: `digi-drop ${dragging ? "dragging" : ""}`,
          onDragOver: event => { if (event.dataTransfer.types.includes("Files")) { event.preventDefault(); event.stopPropagation(); setDragging(true); } },
          onDragLeave: event => { if (!event.currentTarget.contains(event.relatedTarget)) setDragging(false); },
          onDrop: event => { event.preventDefault(); event.stopPropagation(); setDragging(false); add(event.dataTransfer.files); },
          onPaste: event => {
            const pasted = Array.from(event.clipboardData.files);
            if (!pasted.length) return;
            event.preventDefault(); event.stopPropagation(); add(pasted);
          }, tabIndex: 0, "aria-label": "拖放或粘贴素材" },
        h(Icon, { name: "upload", size: 23 }), h("strong", null, "拖入图片或视频"),
        h("small", null, "支持桌面、文件夹或微信提供的文件"),
        h("input", { type: "file", "aria-label": "本机素材文件", ref: input, hidden: true, multiple: true,
          accept: Object.keys(formats).map(ext => "." + ext).join(","),
          onChange: event => { add(event.target.files); event.target.value = ""; } }),
        h(Button, { onClick: () => input.current.click(), disabled: action.busy }, "选择本机文件")),
        files.length > 0 && h("div", { className: "digi-queue" },
          h("div", { className: "digi-listbar" }, h("strong", null, `待归档 · ${files.length}`),
            h(Button, { tone: "text", disabled: action.busy, onClick: () => { setFiles([]); setPlan(null); action.set(""); } }, "清空")),
          h("ul", null, files.map((file, index) => h("li", { key: index }, file.name)))),
        h(Field, { label: "所属项目" }, h("select", { value: project, disabled: action.busy,
          onChange: e => { setProject(e.target.value); setPlan(null); } }, selectOptions(projectItems(items), "自动匹配项目"))),
        h(Field, { label: "素材类型" }, h("select", { value: stage, disabled: action.busy,
          onChange: e => { setStage(e.target.value); setPlan(null); } },
        Object.entries(stages).map(([id, label]) => h("option", { key: id, value: id }, label)))),
        h(Field, { label: "归档指令" }, h("textarea", { rows: 2, value: instruction, required: true, maxLength: 240,
          disabled: action.busy, placeholder: "例：把这些归到第一集第一个镜头，二采放大",
          onChange: e => { setInstruction(e.target.value); setPlan(null); } })),
        h(Button, { type: "submit", tone: plan ? "" : "primary", disabled: action.busy || !files.length || !instruction.trim() }, "预览归档"),
        plan && h("section", { className: "digi-review", "aria-label": "归档清单" },
          h("strong", null, `${plan.project} / 第 ${plan.episode_number} 集 / 镜头 ${plan.shot_number}`),
          h("small", { className: "digi-break" }, plan.folder),
          h("small", null, `${stages[plan.stage]} · ${plan.files.length} 个文件 · 确认后才复制`),
          h("ul", { className: "digi-manifest" }, plan.files.map((file, index) => h("li", { key: index }, file.name))),
          h(Button, { tone: "primary", onClick: confirm, disabled: action.busy }, "确认归档")),
        h(Status, { state: action }),
        !plan && action.text.startsWith("已归档") && h(Button, { onClick: () => select("library") }, "到素材库查看")));
  }
  return { Library, Archive, Storage };
}
