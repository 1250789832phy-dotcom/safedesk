const taskStates = { received: "已接收", clarifying: "待补充", planned: "已规划", waiting_confirmation: "待确认",
  running: "执行中", verifying: "验收中", succeeded: "已完成", failed: "失败", blocked: "已阻止" };
const decisions = { pass: "通过", fail: "未通过", insufficient_evidence: "证据不足", error: "验收出错", timeout: "验收超时" };

export function createAgentViews(k) {
  const { h, React, Button, Field, Status, Empty, Card, request, useAction, useRead } = k;
  const { useState, useEffect, useRef } = React;
  const post = (path, data, headers) => request(path, { method: "POST", data, headers });
  const text = value => h("pre", { className: "digi-output" }, typeof value === "string" ? value : JSON.stringify(value, null, 2));
  const choice = (options, props = {}) => h("select", props,
    options.map(([id, label]) => h("option", { key: id, value: id }, label)));

  function Tasks() {
    const [version, setVersion] = useState(0);
    const [selected, setSelected] = useState(null);
    const [description, setDescription] = useState("");
    const recognition = useRef(null);
    const [recording, setRecording] = useState(false);
    const history = useRead("/tasks", version);
    const action = useAction();
    const SpeechRecognition = globalThis.SpeechRecognition || globalThis.webkitSpeechRecognition;
    useEffect(() => () => {
      recognition.current?.abort();
      globalThis.speechSynthesis?.cancel();
    }, []);
    function dictate() {
      try {
        const speech = new SpeechRecognition();
        recognition.current = speech;
        speech.lang = "zh-CN";
        speech.onresult = event => setDescription(value => (value + (value ? "\n" : "") + event.results[0][0].transcript).slice(0, 4000));
        speech.onerror = event => { if (event.error !== "aborted") action.set("语音输入未完成：" + event.error, true); };
        speech.onend = () => { recognition.current = null; setRecording(false); };
        speech.start();
        setRecording(true);
      } catch (error) { action.set(error.message, true); }
    }
    return h("div", { className: "digi-stack" },
      h("form", { className: "digi-stack", onSubmit: event => {
        event.preventDefault();
        const output = new FormData(event.currentTarget).get("output");
        if (!description.trim()) return;
        return action.run("任务正在运行，完成后将显示执行与验收结果…", async () => {
          const task = await post("/tasks", { task: description.trim(), output_preference: output },
            { "Idempotency-Key": crypto.randomUUID() });
          setSelected(task);
          setVersion(value => value + 1);
          if (output !== "text" && task.status === "succeeded" && task.report && globalThis.speechSynthesis) {
            const speech = new SpeechSynthesisUtterance(task.report); speech.lang = "zh-CN";
            speechSynthesis.cancel(); speechSynthesis.speak(speech);
          }
          return "";
        });
      } },
      h(Field, { label: "任务内容" }, h("textarea", { rows: 3, required: true, maxLength: 4000,
        value: description, onChange: e => setDescription(e.target.value), placeholder: "例：读取工作区中的 example.txt", disabled: action.busy })),
      h("div", { className: "digi-actions" },
        SpeechRecognition && h(Button, { disabled: action.busy,
          onClick: recording ? () => recognition.current?.stop() : dictate }, recording ? "停止录音" : "语音输入"),
        SpeechRecognition && recording && h(Button, { onClick: () => recognition.current?.abort() }, "取消录音")),
      h(Field, { label: "输出方式" }, choice([["text", "文字"], ["both", "文字和语音"], ["voice", "语音"]],
        { name: "output", disabled: action.busy })),
      h(Button, { type: "submit", tone: "primary", disabled: action.busy || recording || !description.trim() }, "运行任务"),
      h(Status, { state: action })),
      selected && h(TaskReport, { task: selected }),
      h("section", { className: "digi-stack" },
        h("div", { className: "digi-listbar" }, h("strong", null, "最近任务"),
          h(Button, { icon: "refresh", tone: "icon", "aria-label": "刷新任务", onClick: () => setVersion(value => value + 1) })),
        history.error && h(Status, { state: { text: history.error, error: true } }),
        !history.loading && !history.error && !history.data?.length && h(Empty, { icon: "tasks", title: "还没有任务" }),
        history.data?.slice(0, 20).map(task => h("button", { className: "digi-history", type: "button", key: task.task_id,
          "aria-pressed": selected?.task_id === task.task_id, onClick: () => setSelected(task) },
        h("span", null, task.request), h("small", null, taskStates[task.status] || task.status)))),
      h(Card, { title: "检索评测" }, h(Evaluation)),
      h(Card, { title: "工作区文本变更" }, h(Changes)));
  }
  function TaskReport({ task }) {
    return h("section", { className: "digi-report", "aria-label": "任务详情", key: task.task_id },
      h("div", { className: "digi-listbar" }, h("strong", null, "执行结果"),
        h("span", { className: "digi-pill" }, taskStates[task.status] || task.status)),
      h("p", { className: "digi-break" }, task.clarification_question || task.report || "暂无任务报告。"),
      h(Card, { title: "Planner · 执行计划", open: true },
        h("p", null, task.plan?.summary || "没有生成计划。"),
        task.plan?.acceptance_criteria?.length ? h("ul", null,
          task.plan.acceptance_criteria.map((item, index) => h("li", { key: index }, item))) : null),
      h(Card, { title: `工具记录 · ${task.trace?.length || 0}` },
        task.trace?.length ? task.trace.map((step, index) => h("div", { key: index, className: "digi-step" },
          h("strong", null, step.tool_name), h("small", null, step.ok ? "已执行" : "未完成"), text(step.message))) :
          h("p", null, "没有工具调用。"),
        h("small", null, `检索：${task.retrieval_mode || "disabled"}${task.retrieval_provider ? " / " + task.retrieval_provider : ""}`),
        task.context_sources?.length ? text(task.context_sources.join("\n")) : null),
      h(Card, { title: "Verifier · 独立验收", open: true },
        h("p", null, task.verification ? `${decisions[task.verification.decision] || task.verification.decision}：${task.verification.reason}` :
          "该任务没有独立验收结果。")));
  }
  function Models() {
    return h(React.Fragment, null, h(Card, { title: "Agent 模型" }, h(ModelForm, { scope: "model" })),
      h(Card, { title: "语义检索 · Embedding" }, h(ModelForm, { scope: "embedding" })));
  }
  function ModelForm({ scope }) {
    const embedding = scope === "embedding";
    const route = "/settings/" + scope;
    const saved = useRead(route);
    const [updated, setUpdated] = useState(null);
    const [models, setModels] = useState([]);
    const [details, setDetails] = useState({});
    const action = useAction();
    const current = updated || saved.data;
    const protocols = embedding ? [["dashscope", "DashScope"], ["openai", "OpenAI 兼容"]] :
      [["chat_completions", "Chat Completions"], ["responses", "Responses"]];
    if (saved.error) return h(Status, { state: { text: saved.error, error: true } });
    if (!current) return h("p", { className: "digi-muted" }, "正在读取配置…");
    const values = { base_url: current.base_url || "", model: current.model || "",
      protocol: current.protocol || protocols[0][0], api_key: "", ...details };
    const edit = event => {
      const { name, value } = event.target;
      if (name === "base_url" || name === "api_key") setModels([]);
      setDetails(previous => ({ ...previous, [name]: value }));
    };
    const field = (label, name, props) => h(Field, { label }, h("input", { name, value: values[name], onChange: edit, ...props }));
    const run = (method, suffix, data, message, onResult) => action.run(message, async () => {
      const result = await request(route + suffix, { method, data });
      return onResult(result);
    });
    const update = (result, message) => { setUpdated(result); setDetails({}); setModels([]); return message; };
    const mode = embedding ? { saved: "API 混合检索", local: "本地检索", environment: "由环境变量管理" }[current.source] :
      { mock: "模拟模式", api: "真实模型", environment: "由环境变量管理" }[current.mode] || current.mode;
    return h("div", { className: "digi-stack" },
      h("div", { className: "digi-listbar" }, h("span", { className: "digi-pill" }, mode),
        current.has_api_key && h("small", null, "密钥已保存")),
      current.load_error && h(Status, { state: { text: "已存配置未能恢复，请检查后重新配置。", error: true } }),
      current.source !== "environment" && h("form", { className: "digi-stack", autoComplete: "off", onSubmit: event => {
        event.preventDefault();
        return run("PUT", "", values, "正在保存配置…", result => update(result, "已保存并启用。"));
      } },
        h("fieldset", { disabled: action.busy, className: "digi-stack" },
          field("API 地址", "base_url", { type: "url", required: true, maxLength: 2000, placeholder: "https://api.example.com/v1", spellCheck: false }),
          field("模型名称", "model", { required: true, maxLength: 200, spellCheck: false }),
          models.length > 0 && h(Field, { label: "上游模型" }, choice([["", "选择上游模型"], ...models.map(id => [id, id])],
            { value: models.includes(values.model) ? values.model : "", name: "model", onChange: edit })),
          h(Field, { label: "接口协议" }, choice(protocols, { name: "protocol", value: values.protocol, onChange: edit })),
          field("API Key", "api_key", { type: "password", maxLength: 4096, placeholder: current.has_api_key ? "留空保留已存密钥" : "填写密钥" }),
          h("div", { className: "digi-actions" },
            h(Button, { type: "submit", tone: "primary" }, "保存并启用"),
            h(Button, { onClick: event => {
              if (event.currentTarget.form.reportValidity()) return run("POST", "/test", values, "正在测试连接…",
                result => result.message || `连接成功 · ${result.dimensions} 维`);
            } }, "测试连接"),
            !embedding && h(Button, { disabled: !values.base_url, onClick: () => run("POST", "/models",
              { base_url: values.base_url, api_key: values.api_key }, "正在获取模型…",
              result => { setModels(result.models); return result.message; }) }, "获取模型"),
            !embedding && current.mode !== "mock" && h(Button, { onClick: () => run("POST", "/mock", undefined, "正在切换…",
              result => update(result, "已切换到模拟模式。")) }, "切换模拟模式"),
            (current.has_api_key || current.load_error) && h(Button, { tone: "danger", onClick: () => {
              if (globalThis.confirm("清除这项已保存的配置和密钥？")) return run("DELETE", "", undefined, "正在清除…",
                result => update(result, "已清除配置。"));
            } }, "清除配置")))),
      h(Status, { state: action }));
  }
  function Evaluation() {
    const [version, setVersion] = useState(0);
    const [mode, setMode] = useState("hybrid");
    const [report, setReport] = useState(null);
    const datasets = useRead("/eval/datasets", version);
    const providers = useRead("/eval/providers", version);
    const runs = useRead("/eval/runs?limit=5", version);
    const action = useAction();
    return h("div", { className: "digi-stack" },
      h(Button, { icon: "refresh", onClick: () => setVersion(value => value + 1) }, "刷新评测"),
      (datasets.error || providers.error || runs.error) && h(Status, { state: { text: datasets.error || providers.error || runs.error, error: true } }),
      h("form", { className: "digi-stack", onSubmit: event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const [dataset, version] = JSON.parse(form.get("dataset"));
        return action.run("正在运行检索评测…", async () => {
          setReport(await post("/eval/runs", { dataset, version, mode, rerank: form.has("rerank"),
            provider: mode === "keyword" ? "local_hash" : form.get("provider") }));
          setVersion(value => value + 1);
          return "评测已生成。";
        });
      } },
      h(Field, { label: "数据集" }, choice([["", "请选择数据集"], ...(datasets.data || []).map(d =>
        [JSON.stringify([d.name, d.version]), `${d.name} · v${d.version}`])], { name: "dataset", required: true })),
      h(Field, { label: "检索模式" }, choice([["hybrid", "混合检索"], ["keyword", "关键词"], ["embedding", "向量"]],
        { value: mode, onChange: event => setMode(event.target.value) })),
      mode !== "keyword" && h(Field, { label: "向量来源" }, choice((providers.data || []).filter(p => p.available).map(p =>
        [p.id, p.name]), { name: "provider", required: true })),
      h("label", { className: "digi-check" }, h("input", { type: "checkbox", name: "rerank" }), "重排"),
      h(Button, { type: "submit", disabled: action.busy || !datasets.data?.length }, "运行评测")),
      runs.data?.map(run => h(Button, { key: run.id, disabled: action.busy, onClick: () => action.run("正在读取评测…", async () => {
        setReport(await request(`/eval/runs/${encodeURIComponent(run.id)}`)); return "";
      }) }, `查看 ${run.dataset || "评测"} · ${run.id.slice(0, 8)}`)),
      h(Status, { state: action }),
      report && text(report));
  }
  function Changes() {
    const [preview, setPreview] = useState(null);
    const [id, setId] = useState("");
    const action = useAction();
    return h("div", { className: "digi-stack" },
      h("p", { className: "digi-muted" }, "先预览文本差异，再确认写入。写入已有文件时会创建原内容备份。"),
      h("form", { className: "digi-stack", onChange: () => setPreview(null), onSubmit: event => {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        setPreview(null);
        return action.run("正在生成差异…", async () => {
          const result = await post("/changes/proposals", { path: fields.get("path").trim(), content: fields.get("content") });
          if (result.diff) setPreview(result);
          return result.diff ? `请核对：${result.path}` : "文件内容没有变化。";
        });
      } },
        h(Field, { label: "工作区相对路径" }, h("input", { name: "path", maxLength: 300, required: true, disabled: action.busy })),
        h(Field, { label: "拟写入内容" }, h("textarea", { name: "content", rows: 3, maxLength: 100000, disabled: action.busy })),
        h(Button, { type: "submit", disabled: action.busy }, "预览差异")),
      preview && h("section", { className: "digi-review" }, text(preview.diff),
        h(Button, { tone: "primary", disabled: action.busy, onClick: () => action.run("正在应用并备份…", async () => {
          const token = preview.confirmation_token;
          const result = await post(`/changes/proposals/${encodeURIComponent(token)}/apply`, { confirmed: true, confirmation_token: token });
          setPreview(null);
          if (result.change_id) setId(result.change_id);
          return result.message || "已应用变更。";
        }) }, "确认写入")),
      h("form", { className: "digi-stack", onSubmit: event => {
        event.preventDefault();
        if (!id.trim() || !globalThis.confirm("恢复这项变更的备份？")) return;
        return action.run("正在回滚…", async () => {
          const result = await post(`/changes/${encodeURIComponent(id.trim())}/rollback`);
          setPreview(null);
          return result.message || "已回滚。";
        });
      } }, h(Field, { label: "改动编号" }, h("input", { value: id, required: true, maxLength: 200, disabled: action.busy,
        onChange: e => setId(e.target.value) })), h(Button, { type: "submit", tone: "danger", disabled: action.busy }, "回滚变更")),
      h(Status, { state: action }));
  }
  return { Tasks, Models };
}
